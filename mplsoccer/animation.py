"""`mplsoccer.animation` is a Python module for animating
data on a pitch.

It contains a `animate` function that takes a long-form
dataframe and layer classes saying what to draw in each frame."""

import copy
import warnings

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib import transforms
from matplotlib.animation import FuncAnimation, PillowWriter, writers
from matplotlib.axis import Axis
from matplotlib.cbook import normalize_kwargs
from matplotlib.cm import ScalarMappable
from matplotlib.colors import Normalize, to_rgba_array
from matplotlib.path import Path
from matplotlib.spines import Spine
from matplotlib.text import Text

from .quiver import arrows
from .scatterutils import arrowhead_marker


__all__ = ['animate', 'AnimationScatter', 'AnimationText',
           'AnimationLines', 'AnimationArrows', 'AnimationSurface',
           'AnimationTrail', 'AnimationHull', 'AnimationPolygon',
           'AnimationScoreboard', 'AnimationFollow', 'GifWriter',
           'halfcircle_marker']


def _label_text(value):
    """The label text for one entity: '' for missing values, and
    whole-number floats without the '.0' (a jersey column with NaN for
    the ball is float dtype, so 7 would otherwise read '7.0')."""
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return ''
    if isinstance(value, (float, np.floating)) and float(value).is_integer():
        return str(int(value))
    return str(value)


def _as_index(column):
    """A dataframe column as a pandas Index. A Polars column goes through a
    list, as the numpy array that pandas would read has lost its time zone."""
    if not isinstance(column, pd.Series) and hasattr(column, 'to_list'):
        column = column.to_list()
    return pd.Index(column)


def _frame_keys(data, frame):
    """Each row's frame: the sorted source keys and the row's position in
    them. A list of columns is a composite key whose keys are tuples."""
    columns = frame if isinstance(frame, (list, tuple)) else [frame]
    keys = [_as_index(data[column]) for column in columns]
    # checked per column, because factorize accepts a composite key with
    # one part missing
    if any(key.hasnans for key in keys):
        raise ValueError(f'frame column(s) {frame!r} have missing values.')
    if len(keys) == 1:                    # one column: keys stay scalars
        codes, uniques = keys[0].factorize(sort=True)
        f_index = uniques.to_numpy()
        if f_index.dtype.kind in 'mM':
            # times as Timestamps/Timedeltas, like the keys of a dict made
            # from the dataframe. Before numpy 2.2 the same time as a numpy
            # scalar hashes differently, so looking it up finds nothing
            f_index = uniques.astype(object).to_numpy()
    else:
        codes, uniques = pd.MultiIndex.from_arrays(keys).factorize(sort=True)
        f_index = np.empty(len(uniques), dtype=object)
        f_index[:] = list(uniques)        # keep each key a tuple
    return f_index, codes


def _play_starts(frame_index, length):
    """The position of the first frame of each frame's play. The last
    column of a composite key numbers the frames and the columns before it
    name the play (or period, or match). Numbers that jump by ``length``
    frames or more start a play too: clips cut from the same match."""
    composite = isinstance(frame_index[0], tuple)
    is_start = np.zeros(len(frame_index), dtype=bool)
    if composite:
        is_start[1:] = [key[:-1] != previous[:-1] for key, previous
                        in zip(frame_index[1:], frame_index[:-1])]
    # through a list, so that numbers in an object column count as numbers
    numbers = pd.Index([key[-1] if composite else key for key in frame_index])
    if numbers.dtype.kind in 'iufmM':          # numbers and times, not text
        steps = pd.Series(numbers).diff()
        within = steps[~is_start].dropna()
        if len(within):
            usual = within.median()            # 10 for every tenth frame
            is_start |= (steps >= usual * length).to_numpy()
    return np.maximum.accumulate(
        np.where(is_start, np.arange(len(frame_index)), 0))


def _entities_by_row_order(f_index, f_codes):
    """ids=None: an entity is a row's position within its frame, so every
    frame needs the same number of rows and the frames must be sorted."""
    counts = np.bincount(f_codes)
    if counts.min() != counts.max():
        raise ValueError(
            f'frame {f_index[counts.argmin()]} has {counts.min()} rows, '
            f'expected {counts.max()}. Pass ids= to reshape by identity.')
    if np.any(np.diff(f_codes) < 0):
        raise ValueError(
            'with ids=None rows are matched by row order, so the dataframe '
            'must be sorted by frame (each frame\'s rows together, frames '
            'ascending): sort_values(frame) first, or pass ids= to match '
            'rows by identity.')
    n_per_frame = counts.max()
    return np.arange(n_per_frame), np.arange(f_codes.size) % n_per_frame


def _entities_by_id(ids, f_codes):
    """ids=column: the sorted entity ids and each row's position in them;
    a (frame, entity) pair may appear only once."""
    e_codes, e_index = pd.Index(ids).factorize(sort=True)
    n_missing = np.count_nonzero(e_codes < 0)
    if n_missing:
        # their code is -1, which indexes the last entity: it would be
        # drawn at the position of the row without an id
        raise ValueError(
            f'{n_missing} rows have no id in ids={ids.name!r}. Give them one '
            f"first, e.g. data[{ids.name!r}].astype(object).fillna('ball') "
            "(in Polars .cast(pl.String).fill_null('ball')), or drop them.")
    pairs = f_codes.astype(np.int64) * e_index.size + e_codes
    n_dup = pairs.size - np.unique(pairs).size
    if n_dup:
        raise ValueError(
            f'{n_dup} rows share a (frame, ids) pair with another row. If '
            'frame numbering restarts (per period or per match) pass frame= '
            "a list of columns, e.g. frame=['period', 'frame'].")
    return e_index.to_numpy(), e_codes


def _scatter(column, codes, n_frames, n_entities):
    """A column as an (n_frames, n_entities) grid, NaN where an entity
    has no row in a frame."""
    if isinstance(column, pd.Series):
        # np.asarray does not take the pd.NA of a nullable column before
        # pandas 2.2
        values = column.to_numpy(dtype=float, na_value=np.nan)
    else:
        values = np.asarray(column, dtype=float)
    grid = np.full((n_frames, n_entities), np.nan)
    grid[codes] = values
    return grid


def _pick(grid, sel):
    """The selected entities of an (n_frames, n_entities, ...) grid, with
    NaN for the -1 of an id that is not in the data."""
    picked = grid[:, sel]                      # a copy
    picked[:, sel < 0] = np.nan
    return picked


def _entity_attrs(data, attrs, e_index, e_codes):
    """Per-entity text from a column (first row wins) or a mapping keyed
    by entity id."""
    out = {}
    first = np.unique(e_codes, return_index=True)[1]
    for name, col in (attrs or {}).items():
        if col is None:
            continue
        if isinstance(col, str):
            values = np.asarray(data[col])[first]
        else:
            if hasattr(col, 'to_dict'):      # pandas Series
                if col.index.has_duplicates:
                    raise ValueError(
                        f'{name}= mapping has duplicate entity ids in its index.')
                mapping = col.to_dict()
            else:
                mapping = dict(col)
            values = [mapping.get(e) for e in e_index]
            if not any(v is not None for v in values):
                ent, key = e_index[0], next(iter(mapping), None)
                raise ValueError(
                    f'{name}= mapping matched 0 of {len(e_index)} entities; '
                    f'entity ids look like {ent!r} ({type(ent).__name__}) but '
                    f'mapping keys look like {key!r} ({type(key).__name__}).')
        out[name] = np.array([_label_text(v) for v in values], dtype=object)
    return out


class Frames:
    """The ingested clip handed to every layer, and to user callables
    ``(frames, i)`` where ``i`` is the 0-based frame position.

    Attributes
    ----------
    xy : ndarray, shape (n_frames, n_entities, 2)
        Positions in the drawn axes' coordinates: on a vertical pitch x
        and y are already swapped (see ``swapped``). NaN where an entity
        has no row in a frame.
    frame_index : ndarray, shape (n_frames,)
        The source frame key of each frame position, in play order
        (sorted; tuples for a composite ``frame=`` key, and pandas
        Timestamps or Timedeltas for times).
    entity_index : ndarray, shape (n_entities,)
        The entity id of each entity position, sorted.
    swapped : bool
        Whether the pitch is vertical, i.e. ``xy`` is (provider y,
        provider x). Geometry a callable returns to a layer is always in
        provider coordinates: the layer swaps it itself.
    """

    def __init__(self, xy, attrs, entity_index, frame_index, source=None,
                 codes=None, swapped=False):
        self.xy = xy
        self.attrs = attrs                # name -> (n_entities,) array
        self.entity_index = entity_index
        self.frame_index = frame_index
        self.swapped = swapped
        self.channels = {}                # name -> (n_frames, n_entities)
        # the source dataframe and each row's (frame, entity) position, so
        # channel columns can be read lazily: a layer names the column and
        # the block scatters it on first access, so the column name appears
        # exactly once, on the layer that consumes it
        self._source = source
        self._codes = codes

    @classmethod
    def from_columns(cls, data, frame, x, y, ids=None, attrs=None):
        if len(data) == 0:
            raise ValueError('data has no rows.')
        f_index, f_codes = _frame_keys(data, frame)
        if ids is None:
            e_index, e_codes = _entities_by_row_order(f_index, f_codes)
        else:
            e_index, e_codes = _entities_by_id(data[ids], f_codes)
        codes = (f_codes, e_codes)
        xy = np.stack([_scatter(data[x], codes, f_index.size, e_index.size),
                       _scatter(data[y], codes, f_index.size, e_index.size)],
                      axis=-1)
        out_attrs = _entity_attrs(data, attrs, e_index, e_codes)
        return cls(xy, out_attrs, e_index, f_index, source=data, codes=codes)

    def select(self, ids):
        """The entity positions of a layer's ids=, in the order given, so
        that a list of colours lines up with them. An id that is not in the
        data (a squad player who stays on the bench) gives -1."""
        if ids is None:
            return np.arange(self.entity_index.size)
        unordered = isinstance(ids, (set, frozenset))
        ids = list(ids) if pd.api.types.is_list_like(ids) else [ids]
        # an Index and not an array, which would turn the numbers in a mixed
        # list like [7, 'ball'] into strings. A dataframe column repeats its
        # ids, which must not draw an entity more than once
        sel = pd.Index(self.entity_index).get_indexer(pd.Index(ids).unique())
        if (sel < 0).all():
            given = (f'look like {ids[0]!r} ({type(ids[0]).__name__})'
                     if ids else 'are empty')
            raise ValueError(
                f'ids= matched 0 of {self.entity_index.size} entities; '
                f'entity ids look like {self.entity_index[0]!r} '
                f'({type(self.entity_index[0]).__name__}) but the layer\'s '
                f'ids {given}.')
        # the order of a set differs from run to run: sort it, as without ids
        return np.sort(sel[sel >= 0]) if unordered else sel

    def positions(self, sel):
        """The (n_frames, n_selected, 2) positions of a subset."""
        return _pick(self.xy, sel)

    def attr(self, name, sel):
        """Attr values for a subset, or None if the column wasn't passed."""
        if name in self.attrs:
            return np.where(sel < 0, '', self.attrs[name][sel])
        return None

    def channel(self, name, sel):
        """A channel's full (n_frames, n_selected) time series,
        scattered lazily from the source column on first access."""
        if name not in self.channels:
            if self._source is None or name not in self._source:
                available = (list(self._source.columns)
                             if self._source is not None else [])
                raise KeyError(
                    f'channel {name!r} not found in the data; '
                    f'available columns: {available}')
            self.channels[name] = _scatter(self._source[name], self._codes,
                                           self.n_frames, self.entity_index.size)
        return _pick(self.channels[name], sel)

    @property
    def n_frames(self):
        return self.xy.shape[0]


# ---------------------------------------------------------------- layers

_EMPTY_PATH = Path(np.empty((0, 2)))


def _text_path(text, prop=None):
    """The TextPath outline of a text at size 100. TextPath draws a line
    break as a missing character, so the lines are stacked here: centred, and
    as far apart as matplotlib's Text puts them."""
    from matplotlib.textpath import TextPath

    def outline(line):
        return TextPath((0, 0), line, size=100, prop=prop)

    lines = text.split('\n')
    if len(lines) == 1:
        return outline(text)
    lp = outline('lp').get_extents()           # what Text measures lines by
    drop = lp.y0 - 1.2 * lp.y1
    paths = []
    for k, line in enumerate(lines):
        if line.strip():
            path = outline(line)
            ink = path.get_extents()
            paths.append(transforms.Affine2D().translate(
                -(ink.x0 + ink.x1) / 2, k * drop).transform_path(path))
    return Path.make_compound_path(*paths)


def _ink_centred_glyphs(labels, prop=None):
    """The outline of each label, with its measured ink box centred on the
    origin (the TextPatch idea, points-sized downstream via the collection
    ``sizes`` machinery)."""
    paths = []
    for lab in labels:
        if not str(lab).strip():               # no label: draw nothing
            paths.append(_EMPTY_PATH)
            continue
        tp = _text_path(str(lab), prop)
        ink = tp.get_extents()
        centre = transforms.Affine2D().translate(
            -(ink.x0 + ink.x1) / 2, -(ink.y0 + ink.y1) / 2)
        paths.append(centre.transform_path(tp))
    return paths


def _font_kwargs(kwargs):
    """Split the text styling out of ``kwargs``, REMOVING those keys so
    the remainder can be forwarded to a collection untouched. Returns
    the FontProperties and the font size in points (named sizes such as
    'large' resolve through FontProperties, so rcParams apply)."""
    from matplotlib.font_manager import FontProperties
    prop = kwargs.pop('fontproperties', kwargs.pop('font_properties', None))
    prop = FontProperties() if prop is None else prop.copy()
    for setter, keys in ((prop.set_family, ('fontfamily', 'family')),
                         (prop.set_weight, ('fontweight', 'weight')),
                         (prop.set_style, ('fontstyle', 'style')),
                         (prop.set_size, ('fontsize', 'size'))):
        value = kwargs.pop(keys[0], kwargs.pop(keys[1], None))
        if value is not None:
            setter(value)
    return prop, prop.get_size_in_points()


def _pop_cmap_kwargs(kwargs):
    """Remove the colormap kwargs so the rest can be forwarded untouched."""
    return {k: kwargs.pop(k, None) for k in ('cmap', 'norm', 'vmin', 'vmax')}


def _pop_scatter_styling(kwargs):
    """Remove the kwargs that ax.scatter turns into colours, sizes and
    linewidths so the rest can be forwarded untouched."""
    keys = ('s', 'c', 'color', 'facecolor', 'edgecolor', 'linewidth',
            'alpha', 'cmap', 'norm', 'vmin', 'vmax', 'plotnonfinite')
    return {k: kwargs.pop(k) for k in keys if k in kwargs}


def _per_entity(values, n, name):
    """``values`` as one row per entity: a single value broadcasts, a
    sequence must have one entry per entity (as ``ax.scatter`` does)."""
    values = np.asarray(values)
    if len(values) == 1:
        return np.repeat(values, n, axis=0)
    if len(values) != n:
        raise ValueError(f'{name}= needs one value or one per entity '
                         f'({n}), got {len(values)}.')
    return values


def _entity_colors(rgba, n, name):
    """RGBA rows as one colour per entity; no rows at all is what
    matplotlib makes of the colour 'none'."""
    return _per_entity(list(rgba) or ['none'], n, name)


def _facing(degrees_clockwise, swapped):
    """The screen angle (radians anticlockwise from +x) of a marker
    facing ``degrees_clockwise`` from the direction of play: the rule
    of the static ``scatter_rotation`` (0 is to the right on a
    horizontal pitch and up on a vertical one)."""
    angle = -np.radians(degrees_clockwise)
    return angle + np.pi / 2 if swapped else angle


class _Mapped:
    """A channel or a surface mapped through a colormap — the animated
    analogue of ``ax.scatter(c=values, cmap=..., norm=...)``. The norm
    is fixed over ALL frames up front, so a colour means the same thing
    throughout the clip (per-frame autoscaling would recolour every
    frame)."""

    def __init__(self, values, cmap=None, norm=None, vmin=None, vmax=None):
        if isinstance(norm, Normalize) and not (vmin is None and vmax is None):
            raise ValueError('pass norm= or vmin=/vmax=, not both.')
        self.values = values
        # resolves names such as 'viridis' and 'log'
        mappable = ScalarMappable(norm=norm, cmap=cmap)
        mappable.set_clim(vmin, vmax)
        # drawing would set limits left open from the first frame alone
        # (flattened, as a log norm cannot scale a three-dimensional stack)
        mappable.norm.autoscale_None(np.ma.masked_invalid(values).ravel())
        self.cmap, self.norm = mappable.cmap, mappable.norm

    def rgba(self, values):
        return self.cmap(self.norm(np.ma.masked_invalid(values)))


class AnimationScatter:
    """Animated markers for a group of entities (players / ball /
    referee).

    One layer per visual group (home, away, ball) — marker and zorder
    are per layer, so split groups on those; everything else is plain
    ``ax.scatter`` styling forwarded untouched. Per-frame styling names
    a COLUMN: ``hue='speed'`` colours each marker by that column through
    ``cmap``/``norm`` (seaborn's ``hue``; ``c``/``color`` stay literal
    colours), and ``s='size'`` sizes it in points squared.

    Parameters
    ----------
    ids : list, optional
        Entity ids (values from animate's ``ids=`` column) this layer
        draws, the last one on top. None draws every entity, in sorted
        order. Ids matching no entity raise.
    label : bool, default False
        Also draw each entity's label (the animate ``label=`` column)
        upright inside its marker. Labels are interleaved into the same
        collection directly after their marker, so a player in front
        occludes the player behind INCLUDING their number — separate
        marker and text layers cannot do that (their z-order is
        layer-level, so an occluded player's number floats up onto the
        circle covering them).
    labelcolor : color, optional
        Label colour, default ``rcParams['text.color']``; pick for
        contrast with the marker face.
    rotation : str, optional
        Name of a per-frame column with each entity's orientation in
        DEGREES CLOCKWISE, 0 = the direction of play (to the right on a
        horizontal pitch, up on a vertical one) — the same convention
        as ``pitch.scatter(rotation_degrees=)``, and what
        ``pitch.calculate_angle_and_distance(..., degrees=True)``
        returns, e.g. from positions and velocities
        ``pitch.calculate_angle_and_distance(x, y, x + vx, y + vy,
        degrees=True)[0]``. NFL Big Data Bowl's ``o``/``dir`` (degrees
        clockwise from +y) convert with ``dir - 90``. The default
        marker becomes mplsoccer's arrowhead (orientation needs a glyph
        with a nose — symmetric markers are 180-degree ambiguous);
        labels stay upright. An entity without a value in this column
        is not drawn in that frame.
    hue : str, optional
        A per-frame column to colour each marker by, through ``cmap``/
        ``norm`` (or ``vmin``/``vmax``, fixed over the whole clip) —
        seaborn's ``hue``, so ``c``/``color`` stay literal colours.
        Overrides them. An entity without a value is not drawn in that
        frame, unless ``plotnonfinite=True`` as in ``ax.scatter``.
    ax : matplotlib.axes.Axes, optional
        Draw on this axes instead of the one animate draws on — for
        several pitches in one figure (see ``animate(ax=)``).
    **kwargs
        Forwarded to the scatter/collection: ``s``, ``color``/``c``,
        ``ec``/``edgecolor``, ``lw``/``linewidth``, ``marker``,
        ``alpha``, ``zorder``; one value, or one per entity in the
        order of ``ids``. With label=True also ``fontsize`` and
        ``fontfamily``/``fontweight``/``fontstyle``/``fontproperties``.
        ``s`` may instead name a per-frame column of sizes in points
        squared. Unset styling falls back to rcParams as ``ax.scatter``
        does.

    Examples
    --------
    >>> AnimationScatter(ids=home, s=280, color='#c8102e', ec='black', lw=1,
    ...             label=True, labelcolor='white', fontsize=12, zorder=2)
    >>> AnimationScatter(ids=['ball'], s=40, color='white', ec='black',
    ...             zorder=3)
    >>> AnimationScatter(ids=home, rotation='o', s=200, color='#c8102e',
    ...             label=True, labelcolor='white', zorder=2)
    """

    def __init__(self, ids=None, label=False, labelcolor=None,
                 rotation=None, hue=None, ax=None, **kwargs):
        if isinstance(label, str):
            raise ValueError(
                f'label= is True or False here, not {label!r}. True draws the '
                'label of each entity, which you name in animate(label=). For '
                'a legend use layer.collection.set_label() after animate().')
        self.ids = ids
        self.label = label
        self.labelcolor = labelcolor
        self.rotation = rotation
        self.hue = hue
        self.ax = ax
        self.kwargs = kwargs

    def precompute(self, frames):
        self.sel = frames.select(self.ids)
        kwargs = dict(self.kwargs)             # the layer's own stay intact
        self._hue = self._s = self._angles = None
        if self.hue is not None:
            self._hue = _Mapped(frames.channel(self.hue, self.sel),
                                **_pop_cmap_kwargs(kwargs))
            for key in ('c', 'color', 'fc', 'facecolor', 'facecolors'):
                kwargs.pop(key, None)          # hue overrides literal colours
        if isinstance(kwargs.get('s'), str):
            self._s = frames.channel(kwargs.pop('s'), self.sel)
        if self.rotation is not None:
            self._angles = frames.channel(self.rotation, self.sel)
        self._kwargs = kwargs
        self._xy = frames.positions(self.sel)
        # without a value to draw it by, an entity is left out together with
        # its number, as ax.scatter leaves out the point
        needed = [self._s, self._angles]
        if self._hue is not None and not kwargs.get('plotnonfinite'):
            needed.append(self._hue.values)
        for values in needed:
            if values is not None:
                self._xy[~np.isfinite(values)] = np.nan

    def setup(self, ax, frames):
        self._n = len(self.sel)
        if self.rotation is None and not self.label:
            return self._setup_scatter(ax, frames)
        return self._setup_paths(ax, frames)

    def _scatter_at_origin(self, ax, **kwargs):
        """An ``ax.scatter`` with every marker at the origin and a hue of
        zero, both to be replaced. Given the first frame instead, matplotlib
        would drop the outline and colour of an entity missing from it, and
        they would stay gone for the whole clip."""
        if self._hue is not None:              # the usual mappable scatter
            kwargs.update(c=np.zeros(self._n), cmap=self._hue.cmap,
                          norm=self._hue.norm)
        origin = np.zeros(self._n)
        return ax.scatter(origin, origin, **kwargs)

    def _setup_scatter(self, ax, frames):
        self.collection = self._scatter_at_origin(ax, **self._kwargs)
        self._mappable = True
        # a single-path collection hits Agg's marker-stamping fast path,
        # which rounds every marker to whole pixels — gliding markers hop
        # while text glides, so numbers wobble inside their circles.
        # Per-point path copies force the subpixel path renderer; for a
        # single point, pad with an empty path (draws nothing) instead.
        paths = list(self.collection.get_paths())
        if self._n > 1:
            self.collection.set_paths(paths * self._n)
        elif self._n == 1:
            self.collection.set_paths(paths + [_EMPTY_PATH])
        return self.update(0, frames)

    def _setup_paths(self, ax, frames):
        """One PathCollection with a path per entity (rotated per frame
        when rotation= is set), each followed by its label glyph when
        label=True."""
        from matplotlib.collections import Collection, PathCollection
        from matplotlib.markers import MarkerStyle
        # one spelling per property (ec/edgecolors -> edgecolor, ...);
        # conflicting spellings raise, as they do in matplotlib
        kwargs = normalize_kwargs(self._kwargs, Collection)
        prop, fontsize = _font_kwargs(kwargs)
        marker = kwargs.pop('marker', None)
        if marker is None:
            marker = (arrowhead_marker if self.rotation is not None
                      else plt.rcParams['scatter.marker'])
        style = MarkerStyle(marker)
        self._marker = style.get_path().transformed(style.get_transform())
        # never drawn, only read for the colours, sizes and linewidths that
        # matplotlib makes of the styling, so that it means the same here as
        # for plain markers
        self._styled = self._scatter_at_origin(ax, marker=marker,
                                               **_pop_scatter_styling(kwargs))
        self._styled.remove()
        self._size = _per_entity(self._styled.get_sizes(), self._n, 's')
        linewidths = _per_entity(self._styled.get_linewidth(), self._n,
                                 'linewidth')
        self._glyphs = self._glyph_size = self._labelcolors = None
        if self.label:
            labels = frames.attr('label', self.sel)
            if labels is None:
                raise ValueError('label=True needs label= passed to animate().')
            self._glyphs = _ink_centred_glyphs(labels, prop)
            self._glyph_size = (fontsize / 100) ** 2
            labelcolor = (self.labelcolor if self.labelcolor is not None
                          else plt.rcParams['text.color'])
            self._labelcolors = _entity_colors(      # alpha= fades both
                to_rgba_array(labelcolor, self._styled.get_alpha()),
                self._n, 'labelcolor')
        if self._angles is not None:
            self._screen = _facing(self._angles, frames.swapped)
        faces, edges = self._colors(0)
        self.collection = PathCollection(
            self._paths(0), sizes=self._sizes(0), facecolors=faces,
            edgecolors=edges,
            linewidths=self._interleave(linewidths, [0] * self._n),
            offsets=self._offsets(0),
            offset_transform=ax.transData,
            transform=transforms.IdentityTransform(),
            # only read by a colorbar, as the colours are set directly
            cmap=self._styled.cmap, norm=self._styled.norm,
            **kwargs)                          # zorder, clip_on, ... untouched
        self._mappable = False
        ax.add_collection(self.collection, autolim=False)
        return [self.collection]

    def _interleave(self, values, glyph_values):
        """Per-item values: each entity's, then its glyph's if label=True."""
        if self._glyphs is None:
            return list(values)
        return [v for pair in zip(values, glyph_values) for v in pair]

    def _offsets(self, i):
        return self._interleave(self._xy[i], self._xy[i])

    def _paths(self, i):
        if self._angles is None:
            markers = [self._marker] * self._n
        else:
            # markers are authored pointing +y, so rotate by angle - 90
            # degrees (one without an angle is not drawn: any will do)
            markers = [transforms.Affine2D().rotate(a - np.pi / 2)
                       .transform_path(self._marker)
                       for a in np.nan_to_num(self._screen[i])]
        return self._interleave(markers, self._glyphs)

    def _sizes(self, i):
        sizes = np.nan_to_num(self._s[i]) if self._s is not None else self._size
        return self._interleave(sizes, [self._glyph_size] * self._n)

    def _colors(self, i):
        """The face and the edge colours in frame ``i``, one per item."""
        if self._hue is not None:
            self._styled.set_array(self._hue.values[i])
        self._styled.update_scalarmappable()   # numbers (if any) to colours
        faces = _entity_colors(self._styled.get_facecolor(), self._n, 'color')
        edges = _entity_colors(self._styled.get_edgecolor(), self._n,
                               'edgecolor')
        return (self._interleave(faces, self._labelcolors),
                self._interleave(edges, ['none'] * self._n))

    def update(self, i, frames):
        if self._mappable:
            self.collection.set_offsets(self._xy[i])
            if self._hue is not None:
                self.collection.set_array(self._hue.values[i])
            if self._s is not None:
                self.collection.set_sizes(np.nan_to_num(self._s[i]))
            return [self.collection]
        if self._angles is not None:
            self.collection.set_paths(self._paths(i))
        self.collection.set_offsets(self._offsets(i))
        if self._s is not None:
            self.collection.set_sizes(self._sizes(i))
        if self._hue is not None:
            faces, edges = self._colors(i)
            self.collection.set_facecolor(faces)
            self.collection.set_edgecolor(edges)
        return [self.collection]


def _dict_key(spec, key):
    """A frame key as the dict spells it: a dict made from numpy's times has
    those instead of pandas' Timestamps and Timedeltas."""
    if key not in spec and isinstance(key, (pd.Timestamp, pd.Timedelta)):
        return key.to_numpy()
    return key


def _per_frame(spec, frames, i, default):
    """Resolve a per-frame spec: a callable ``(frames, i)``, a dict
    keyed by source frame id, or a constant used for every frame.
    ``default`` stands in for a frame the dict lacks and for None."""
    if callable(spec):
        value = spec(frames, i)
    elif isinstance(spec, dict):
        value = spec.get(_dict_key(spec, frames.frame_index[i]))
    else:
        return spec
    return default if value is None else value


def _same_kind(key, other):
    """Whether two frame keys can be put in order: numbers with numbers,
    text with text, and tuples of the same length part by part."""
    if isinstance(key, tuple) and isinstance(other, tuple):
        return len(key) == len(other) and all(map(_same_kind, key, other))
    if isinstance(key, tuple) or isinstance(other, tuple):
        return False
    try:
        key < other
    except TypeError:
        return False
    return True


def _check_frame_keys(spec, frames, name):
    """Raise for a dict whose keys are another kind of thing than the
    frames, e.g. text for numbers: it would draw nothing without saying why.
    The right kind may match nothing, as in a clip without a goal."""
    if not isinstance(spec, dict) or not spec:
        return
    if any(_dict_key(spec, key) in spec for key in frames.frame_index):
        return
    key, given = frames.frame_index[0], next(iter(spec))
    if not _same_kind(key, given):
        raise ValueError(
            f'{name} matched 0 of {frames.n_frames} frames; frames look like '
            f'{key!r} ({type(key).__name__}) but the dict keys look like '
            f'{given!r} ({type(given).__name__}).')


def _check_shapes(spec, frames, name):
    """The checks for what a layer draws: a dict must be keyed by frame, and
    a list with one entry per frame is probably meant to be such a dict."""
    _check_frame_keys(spec, frames, name)
    if (isinstance(spec, (list, tuple, np.ndarray))
            and 1 < len(spec) == frames.n_frames):
        warnings.warn(
            f'{name} has one entry for each of the {frames.n_frames} frames, '
            'but a list is drawn whole in every frame. For a different one '
            'per frame pass a dict: {source frame id: [entry]}.')


def _vertex_lists(verts, what):
    """Check a layer was given a LIST of (n, 2) arrays, not one array."""
    if isinstance(verts, np.ndarray) and verts.ndim == 2:
        raise ValueError(f'{what} takes a list of (n, 2) arrays per '
                         'frame; wrap a single array in a list.')
    return [np.asarray(v, dtype=float) for v in verts]


class AnimationLines:
    """Animated lines: polylines through entities and/or supplied segments.

    One matplotlib LineCollection; segment and vertex counts may change
    freely per frame, and frames with no entry (or None) draw nothing.
    NaN entities break their segment rather than drawing to a stale
    position.

    Parameters
    ----------
    groups : list, dict or callable, optional
        Polylines through ENTITIES, connected in the order given. A
        static list of id-lists, all drawn in every frame (e.g. the banks
        of a 4-4-2:
        ``[['2', '3', '4', '5'], ['6', '7', '8', '9'], ['10', '11']]``);
        or, for membership that changes mid-clip, a dict
        ``{source frame id: list of id-lists}`` or a callable
        ``(frames, i) -> list of id-lists`` (resolved once up front).
    segments : list, dict or callable, optional
        SUPPLIED geometry — lists of (n, 2) vertex arrays in the same
        three input forms (NFL scrimmage / first-down lines, anything
        not anchored to entities). A separate argument because entity
        ids are often numeric, so ``[11, 12]`` cannot disambiguate "two
        players" from "a point". Coordinates are in the data's own
        system (never read them back from ``frames.xy``, which is
        already swapped on a vertical pitch); the layer swaps them.
    ax : matplotlib.axes.Axes, optional
        Draw on this axes instead of the one animate draws on — for
        several pitches in one figure (see ``animate(ax=)``).
    **kwargs
        Forwarded to LineCollection: ``colors``, ``linewidths``/``lw``,
        ``alpha``, ``linestyle``, ``zorder``.

    Examples
    --------
    >>> AnimationLines(groups=[['2', '3', '4', '5']], colors='red',
    ...                lw=2, alpha=0.6, zorder=1)
    >>> AnimationLines(segments=[np.array([[35., -1e4], [35., 1e4]])],
    ...                colors='gold', lw=2)
    """

    def __init__(self, groups=None, segments=None, ax=None, **kwargs):
        if groups is None and segments is None:
            raise ValueError('AnimationLines needs groups= and/or segments=.')
        self.groups = groups
        self.segments = segments
        self.ax = ax
        self.kwargs = kwargs
        self._cache = None

    def precompute(self, frames):
        self._pos = {e: k for k, e in enumerate(frames.entity_index)}
        _check_shapes(self.groups, frames, 'groups=')
        _check_shapes(self.segments, frames, 'segments=')
        # per-frame groups make this a frame-derived layer (membership
        # depends on every entity in the frame), so the per-frame work
        # runs once here and update() only indexes
        if any(callable(s) or isinstance(s, dict)
               for s in (self.groups, self.segments)):
            self._cache = [self._resolve(frames, i)
                           for i in range(frames.n_frames)]

    def setup(self, ax, frames):
        from matplotlib.collections import LineCollection
        self.collection = LineCollection(self._segments(frames, 0),
                                         **self.kwargs)
        ax.add_collection(self.collection, autolim=False)
        return [self.collection]

    def _rows(self, group):
        if not pd.api.types.is_list_like(group):
            raise ValueError(
                f'groups= takes a list of id-lists per frame, but {group!r} '
                'is not a list; for one line wrap its ids in a second list, '
                "like [['2', '3', '4']].")
        try:
            return [self._pos[e] for e in group]
        except KeyError as err:
            ids = list(self._pos)
            raise ValueError(
                f'groups= id {err.args[0]!r} is not an entity id; entity '
                f'ids look like {ids[0]!r} ({type(ids[0]).__name__}).') from None

    def _resolve(self, frames, i):
        segs = []
        if self.groups is not None:
            groups = _per_frame(self.groups, frames, i, [])
            segs += [frames.xy[i, self._rows(grp)] for grp in groups]
        if self.segments is not None:
            supplied = _vertex_lists(
                _per_frame(self.segments, frames, i, []), 'segments=')
            if frames.swapped:
                supplied = [v[:, ::-1] for v in supplied]
            segs += supplied
        return segs

    def _segments(self, frames, i):
        if self._cache is not None:
            return self._cache[i]
        return self._resolve(frames, i)

    def update(self, i, frames):
        self.collection.set_segments(self._segments(frames, i))
        return [self.collection]


class AnimationSurface:
    """An animated surface over the pitch (pitch control and friends).

    One matplotlib AxesImage updated with set_array. The layer draws
    surfaces; it does not implement a model — compute values with your
    own model (or a published one) and pass the result.

    Parameters
    ----------
    values : array or callable
        A precomputed (n_frames, ny, nx) stack, or a callable
        ``(frames, i) -> (ny, nx) array`` resolved once up front. Row 0
        is the row at ``ymin`` of the extent (``np.meshgrid`` order,
        drawn with ``origin='lower'``). Masked and NaN cells are not
        drawn.
    extent : tuple
        (xmin, xmax, ymin, ymax) of the grid in the data's own
        coordinates; on a vertical pitch the layer transposes the stack
        and swaps the extent itself.
    ax : matplotlib.axes.Axes, optional
        Draw on this axes instead of the one animate draws on — for
        several pitches in one figure (see ``animate(ax=)``).
    **kwargs
        Forwarded to imshow: ``cmap``, ``norm`` (or ``vmin``/``vmax``),
        ``alpha``, ``interpolation``, ``zorder``. The default ``zorder``
        of 0.7 is above the pitch's stripes and below its lines; a layer
        with a lower one is hidden behind the surface. Colour limits you
        leave out span the whole clip. The axes aspect the pitch set is
        kept unless you pass ``aspect``. For contourf-style bands keep
        the values smooth and pass ``norm=BoundaryNorm(levels, 256)``
        with ``interpolation='bilinear', interpolation_stage='data'`` —
        banding the data itself leaves a blocky compute-grid staircase.

    Examples
    --------
    >>> AnimationSurface(values=control, extent=(-52.5, 52.5, -34, 34),
    ...                  cmap='RdBu', alpha=0.5)
    """

    def __init__(self, values, extent, ax=None, **kwargs):
        self.values = values
        self.extent = extent
        self.ax = ax
        self.kwargs = kwargs

    def precompute(self, frames):
        # np.ma, because np.stack and np.asarray drop the mask
        if callable(self.values):
            self._vals = np.ma.stack([self.values(frames, i)
                                      for i in range(frames.n_frames)])
        else:
            self._vals = np.ma.asarray(self.values)
        if self._vals.ndim != 3 or len(self._vals) != frames.n_frames:
            raise ValueError(
                f'values must have shape (n_frames, ny, nx) with n_frames='
                f'{frames.n_frames}; got {self._vals.shape}.')
        # values/extent arrive in provider data space; on a vertical
        # pitch the block is flipped, so the image flips with it
        self._extent = self.extent
        if frames.swapped:
            self._vals = self._vals.transpose(0, 2, 1)
            e = self.extent
            self._extent = (e[2], e[3], e[0], e[1])
        self._kwargs = dict(self.kwargs)
        self._mapped = _Mapped(self._vals, **_pop_cmap_kwargs(self._kwargs))

    def setup(self, ax, frames):
        # imshow would otherwise reset the aspect the pitch set, and draw the
        # surface under the pitch's stripes and its shaded middle third
        kwargs = {'aspect': ax.get_aspect(), 'zorder': 0.7, **self._kwargs}
        self.im = ax.imshow(self._vals[0], extent=self._extent,
                            origin='lower', cmap=self._mapped.cmap,
                            norm=self._mapped.norm, **kwargs)
        return [self.im]

    def update(self, i, frames):
        self.im.set_array(self._vals[i])
        return [self.im]


class AnimationArrows:
    """Animated arrows from supplied vector channels (e.g. velocity).

    One matplotlib Quiver drawn through mplsoccer's ``arrows``, so the
    styling matches ``pitch.arrows``. A pure renderer: deriving velocity
    from positions, smoothing and unit conversion are your job — one
    ``groupby().diff()`` in pandas. NaN components hide that arrow for
    the frame.

    Parameters
    ----------
    u, v : str
        Dataframe columns with the vector components per entity per
        frame (the data's own coordinates; swapped as a pair on
        vertical pitches). Read lazily — no declaration on animate
        needed.
    ids : list, optional
        Entity ids this layer draws. None draws every entity.
    ax : matplotlib.axes.Axes, optional
        Draw on this axes instead of the one animate draws on — for
        several pitches in one figure (see ``animate(ax=)``).
    **kwargs
        Forwarded to ``pitch.arrows``/quiver: ``color`` (one, or one per
        entity in the order of ``ids``), ``width`` (shaft width in
        points, default 4), ``headwidth``, ``headlength``, ``zorder``.
        Arrows are in data units (``scale=1``), so the tip sits where the
        entity would be one second ahead.

    Examples
    --------
    >>> AnimationArrows(u='u', v='v', ids=players, color='black',
    ...                 width=2, zorder=1.5)
    """

    def __init__(self, u, v, ids=None, ax=None, **kwargs):
        self.u = u
        self.v = v
        self.ids = ids
        self.ax = ax
        self.kwargs = kwargs

    def precompute(self, frames):
        sel = frames.select(self.ids)
        self._xy = frames.positions(sel)
        U = frames.channel(self.u, sel)
        V = frames.channel(self.v, sel)
        if frames.swapped:                   # reflection across y = x
            U, V = V, U
        self._uv = np.stack([U, V], axis=-1)

    def setup(self, ax, frames):
        xy = self._xy[0]
        u, v = self._uv[0, :, 0], self._uv[0, :, 1]
        self.quiver = arrows(xy[:, 0], xy[:, 1], xy[:, 0] + u, xy[:, 1] + v,
                             ax=ax, **self.kwargs)
        return [self.quiver]

    def update(self, i, frames):
        xy = self._xy[i]
        self.quiver.set_offsets(xy)
        # Quiver computes angles from the positions it was created with
        # (XY), which set_offsets does not touch: refresh them so an
        # entity missing at frame 0 still gets its arrow later
        self.quiver.XY = xy
        self.quiver.set_UVC(self._uv[i, :, 0], self._uv[i, :, 1])
        return [self.quiver]


def _halfcircle_path():
    """Half-disk orientation marker: flat chord = front (facing),
    round side = back. Front-back asymmetric, so unambiguous — and one
    closed path, so no overlapping outlines. Authored pointing +y,
    centred on the player position."""
    arc = Path.arc(180, 360)
    verts = np.concatenate([arc.vertices, [arc.vertices[0]]])
    codes = np.concatenate([arc.codes, [Path.CLOSEPOLY]])
    return Path(verts, codes).transformed(
        transforms.Affine2D().translate(0, 0.5))


halfcircle_marker = _halfcircle_path()


class AnimationTrail:
    """Fading comet tails: each entity's path over the recent past.

    One matplotlib LineCollection with a fixed segment count; the alpha
    ramp (faint old -> ``alpha`` new) is built once, so updates only
    move segments. Trails grow in from nothing at the clip start, and
    again at each new play, period or match of a composite ``frame=``
    key (whenever a column before the last one changes, e.g. 'period' in
    ``['period', 'frame']``), and where the frame numbers jump by ``length``
    or more (clips cut from the same match). An absent entity's tail ages
    away naturally instead of leaving a stub.

    Parameters
    ----------
    ids : list, optional
        Entity ids this layer draws. None draws every entity.
    length : int, default 25
        Tail length in frames (e.g. 2 seconds of 25 fps data = 50).
    color : color, optional
        Tail colour, default ``rcParams['lines.color']``; one trail
        layer per visual group, like scatter.
    alpha : float or array, default 0.8
        Opacity at the newest end of the tail, ramping linearly down to
        ``alpha / (length - 1)`` at the old end. Or the whole ramp:
        ``length - 1`` values, oldest segment first — e.g. a
        canvas-style exponential fade
        ``0.5 * 0.85 ** np.arange(length - 1)[::-1]`` keeps a bright
        head and a long faint tail.
    hue : str, optional
        A per-frame column to colour each tail SEGMENT by, through
        ``cmap``/``norm`` (or ``vmin``/``vmax``, fixed over the whole
        clip) — a speed channel paints a trail by how fast the entity
        was moving at that point. Overrides ``color``; the alpha ramp
        still applies.
    ax : matplotlib.axes.Axes, optional
        Draw on this axes instead of the one animate draws on — for
        several pitches in one figure (see ``animate(ax=)``).
    **kwargs
        Forwarded to LineCollection: ``linewidths``/``lw``, ``zorder``.
        ``lw`` may instead name a per-frame column of widths in points.

    Examples
    --------
    >>> AnimationTrail(ids=home, length=30, color='red', lw=2, zorder=1)
    >>> AnimationTrail(ids=home, length=30, hue='speed', cmap='plasma',
    ...                vmin=0, vmax=8, lw='width', zorder=1)
    """

    def __init__(self, ids=None, length=25, color=None, alpha=0.8, hue=None,
                 ax=None, **kwargs):
        self.ids = ids
        self.length = length
        self.color = color
        self.alpha = alpha
        self.hue = hue
        self.ax = ax
        self.kwargs = kwargs

    def precompute(self, frames):
        self.sel = frames.select(self.ids)
        kwargs = dict(self.kwargs)
        self._hue = self._lw = None
        if self.hue is not None:
            self._hue = _Mapped(frames.channel(self.hue, self.sel),
                                **_pop_cmap_kwargs(kwargs))
        for key in ('lw', 'linewidth', 'linewidths'):
            if isinstance(kwargs.get(key), str):
                self._lw = frames.channel(kwargs.pop(key), self.sel)
        self._kwargs = kwargs
        self._xy = frames.positions(self.sel)
        self._starts = _play_starts(frames.frame_index, self.length)

    def _window(self, values, i):
        """The last ``length`` frames of a (n_frames, ...) array, NaN
        padded at the old end so trails grow in at the start of a play."""
        n = self.length
        w = values[max(self._starts[i], i - n + 1):i + 1]
        if len(w) < n:
            pad = np.full((n - len(w),) + w.shape[1:], np.nan)
            w = np.concatenate([pad, w], axis=0)
        return w

    def _segments(self, i):
        w = self._window(self._xy, i)
        segs = np.stack([w[:-1], w[1:]], axis=2)     # (n-1, ents, 2, 2)
        return segs.transpose(1, 0, 2, 3).reshape(-1, 2, 2)

    def _per_segment(self, channel, i):
        """A channel at each segment's newer end, in segment order."""
        return self._window(channel, i)[1:].T.ravel()

    def _colors(self, i):
        rgba = self._hue.rgba(self._per_segment(self._hue.values, i))
        rgba[:, 3] *= np.tile(self._ramp, self._n_ent)
        return rgba

    def setup(self, ax, frames):
        from matplotlib.collections import LineCollection
        from matplotlib.colors import to_rgba
        self._n_ent = len(self.sel)
        if np.ndim(self.alpha) == 0:
            self._ramp = np.linspace(0.0, self.alpha, self.length)[1:]
        else:
            self._ramp = np.asarray(self.alpha, dtype=float)
            if self._ramp.shape != (self.length - 1,):
                raise ValueError(
                    f'alpha= ramp needs length - 1 = {self.length - 1} '
                    f'values (oldest first), got {self._ramp.shape}.')
        kwargs = dict(self._kwargs)
        color = kwargs.pop('colors', self.color)
        if self._hue is not None:
            colors = self._colors(0)
            # only read by a colorbar, as the colours are set directly
            kwargs.update(cmap=self._hue.cmap, norm=self._hue.norm)
        else:                                # the ramp is built once
            base = to_rgba(plt.rcParams['lines.color'] if color is None
                           else color)
            colors = np.tile(np.column_stack(
                [np.tile(base[:3], (self.length - 1, 1)), self._ramp]),
                (self._n_ent, 1))
        if self._lw is not None:
            kwargs['linewidths'] = np.nan_to_num(self._per_segment(self._lw, 0))
        self.collection = LineCollection(self._segments(0), colors=colors,
                                         **kwargs)
        ax.add_collection(self.collection, autolim=False)
        return [self.collection]

    def update(self, i, frames):
        self.collection.set_segments(self._segments(i))
        if self._hue is not None:
            self.collection.set_color(self._colors(i))
        if self._lw is not None:
            self.collection.set_linewidths(
                np.nan_to_num(self._per_segment(self._lw, i)))
        return [self.collection]


class AnimationFollow:
    """A moving view window that follows the action (broadcast camera).

    A VIEW layer: it draws nothing — each frame it slides the axes
    limits along the pitch length so the window is centred on your
    target. The camera path is data you supply: smooth it for inertia
    and clamp it to the pitch, e.g.
    ``np.clip(gaussian_filter1d(ball_x, 20), -52.5 + w/2, 52.5 - w/2)``.
    Size the figure for the window (``width`` by the pitch width plus
    padding), not the whole pitch, or the figure is letterboxed.

    Parameters
    ----------
    target : array, dict or callable
        Window centre in the data's own x per frame: an array aligned
        with the frames, a dict ``{source frame id: x}``, or a callable
        ``(frames, i)`` (resolved once up front). Where it is NaN (or
        None) the camera stays where it was, and at the start of the clip
        it waits where the first target will be.
    width : float
        Window size along the pitch length, in pitch units. Keep it
        constant or the figure aspect breathes.
    ax : matplotlib.axes.Axes, optional
        Follow on this axes instead of the one animate draws on — for
        several pitches in one figure (see ``animate(ax=)``).

    Examples
    --------
    >>> AnimationFollow(target=camera_path, width=44)
    """

    # moving the limits invalidates the background that blitting caches,
    # so animate() turns blitting off when this layer is present
    blit_safe = False

    def __init__(self, target, width, ax=None):
        self.target = target
        self.width = width
        self.ax = ax

    def precompute(self, frames):
        target = self.target
        _check_frame_keys(target, frames, 'target=')
        if callable(target) or isinstance(target, dict):
            target = [_per_frame(target, frames, i, np.nan)
                      for i in range(frames.n_frames)]
        centres = pd.Series(np.asarray(target, dtype=float))
        if len(centres) != frames.n_frames:
            raise ValueError(
                f'target has {len(centres)} values, the clip has '
                f'{frames.n_frames} frames.')
        # gaps are filled here, not by leaving the last view in update, which
        # would show the end of the clip when playback starts again
        self._centres = (centres.where(np.isfinite(centres))
                         .ffill().bfill().to_numpy())

    def setup(self, ax, frames):
        self._ax = ax
        self._vertical = frames.swapped
        lims = ax.get_ylim() if self._vertical else ax.get_xlim()
        self._sign = 1 if lims[1] > lims[0] else -1
        self.update(0, frames)
        return []

    def update(self, i, frames):
        cx = self._centres[i]
        if np.isfinite(cx):                    # NaN if there is no target at all
            half = self._sign * self.width / 2
            if self._vertical:
                self._ax.set_ylim(cx - half, cx + half)
            else:
                self._ax.set_xlim(cx - half, cx + half)
        return []


class AnimationScoreboard:
    """Per-frame text at a fixed screen position: clock, score,
    down-and-distance — and despite the name, any text that changes per
    frame (status lines, narration).

    One matplotlib Text anchored in axes coordinates, so it sits in the
    same screen position on horizontal and vertical pitches.

    Parameters
    ----------
    texts : str, array, dict or callable
        The string per frame: a constant string, an array aligned with
        the frames, a dict ``{source frame id: str}`` (missing frames
        show nothing), or a callable ``(frames, i) -> str``.
    xy : tuple, default (0.02, 0.98)
        Position in axes fractions ((0, 0) = bottom left of the pitch
        axes), top left by default. Give the pitch some room there with
        ``pad_top`` (``Pitch(pad_top=5)``), or the touchline runs through
        the text. Keep it inside the axes: live playback redraws only the
        axes area, so text outside it would not update.
    ax : matplotlib.axes.Axes, optional
        Draw on this axes instead of the one animate draws on — for
        several pitches in one figure (see ``animate(ax=)``).
    **kwargs
        Forwarded to the Text: ``fontsize``, ``color``, ``ha``/``va``
        (default 'left'/'top'), ``fontweight``.

    Examples
    --------
    >>> clock = dict(zip(df['frame_id'], df['timestamp'].astype(str)))
    >>> AnimationScoreboard(texts=clock, fontsize=12, fontweight='bold')
    """

    def __init__(self, texts, xy=(0.02, 0.98), ax=None, **kwargs):
        self.texts = texts
        self.xy = xy
        self.ax = ax
        self.kwargs = kwargs

    def precompute(self, frames):
        _check_frame_keys(self.texts, frames, 'texts=')
        if (not callable(self.texts) and not isinstance(self.texts, (dict, str))
                and len(self.texts) != frames.n_frames):
            raise ValueError(f'texts has {len(self.texts)} entries, the clip '
                             f'has {frames.n_frames} frames.')

    def _resolve(self, frames, i):
        if callable(self.texts) or isinstance(self.texts, (dict, str)):
            return _per_frame(self.texts, frames, i, '')
        return str(np.asarray(self.texts)[i])

    def setup(self, ax, frames):
        kwargs = {'transform': ax.transAxes, 'horizontalalignment': 'left',
                  'verticalalignment': 'top',
                  **normalize_kwargs(self.kwargs, Text)}
        self.text = ax.text(*self.xy, self._resolve(frames, 0), **kwargs)
        return [self.text]

    def update(self, i, frames):
        self.text.set_text(self._resolve(frames, i))
        return [self.text]


class AnimationHull:
    """Animated convex hull around a group of entities — how much pitch
    a team occupies (the animated plot_convex_hull).

    One matplotlib PolyCollection recomputed per frame. NaN entities
    drop out (a red card visibly shrinks the area); fewer than three
    finite points draws nothing. Exclude the keeper or the hull
    stretches to the goal line.

    Parameters
    ----------
    ids : list, optional
        Entity ids forming the hull. None uses every entity.
    ax : matplotlib.axes.Axes, optional
        Draw on this axes instead of the one animate draws on — for
        several pitches in one figure (see ``animate(ax=)``).
    **kwargs
        Forwarded to PolyCollection: ``facecolor``, ``edgecolor``,
        ``alpha``, ``linewidths``/``lw``, ``zorder``.

    Examples
    --------
    >>> AnimationHull(ids=outfield, facecolor='red', edgecolor='red',
    ...               alpha=0.2, zorder=1)
    """

    def __init__(self, ids=None, ax=None, **kwargs):
        self.ids = ids
        self.ax = ax
        self.kwargs = kwargs

    def setup(self, ax, frames):
        from matplotlib.collections import PolyCollection
        self._xy = frames.positions(frames.select(self.ids))
        self.collection = PolyCollection([self._verts(0)], **self.kwargs)
        ax.add_collection(self.collection, autolim=False)
        return [self.collection]

    def _verts(self, i):
        from scipy.spatial import ConvexHull, QhullError
        xy = self._xy[i]
        xy = xy[np.isfinite(xy).all(axis=1)]
        if len(xy) < 3:
            return np.empty((0, 2))
        try:
            return xy[ConvexHull(xy).vertices]
        except QhullError:                     # e.g. collinear players
            return np.empty((0, 2))

    def update(self, i, frames):
        self.collection.set_verts([self._verts(i)])
        return [self.collection]


class AnimationPolygon:
    """Animated polygons with supplied geometry — e.g. the broadcast
    camera's visible-pitch footprint that some providers ship
    (SkillCorner's ``image_corners_projection``).

    One matplotlib PolyCollection. Frames with no entry (or None) draw
    nothing (replays and close-ups have no projection). Geometry is in
    the data's own coordinates (never read it back from ``frames.xy``,
    which is already swapped on a vertical pitch); the layer swaps it.

    Parameters
    ----------
    polys : list, dict or callable
        Lists of (n, 2) vertex arrays: a static list, all of it drawn in
        every frame; for polygons that change, a dict
        ``{source frame id: list of arrays}`` or a callable
        ``(frames, i)`` (resolved once up front).
    ax : matplotlib.axes.Axes, optional
        Draw on this axes instead of the one animate draws on — for
        several pitches in one figure (see ``animate(ax=)``).
    **kwargs
        Forwarded to PolyCollection: ``facecolor``, ``edgecolor``,
        ``alpha``, ``zorder``.

    Examples
    --------
    >>> AnimationPolygon(polys=camera_footprints, facecolor='0.7',
    ...                  alpha=0.3, zorder=0.8)
    """

    def __init__(self, polys, ax=None, **kwargs):
        self.polys = polys
        self.ax = ax
        self.kwargs = kwargs
        self._cache = None

    def precompute(self, frames):
        _check_shapes(self.polys, frames, 'polys=')
        if callable(self.polys) or isinstance(self.polys, dict):
            self._cache = [self._resolve(frames, i)
                           for i in range(frames.n_frames)]

    def _resolve(self, frames, i):
        verts = _vertex_lists(_per_frame(self.polys, frames, i, []), 'polys=')
        if frames.swapped:
            verts = [v[:, ::-1] for v in verts]
        return verts

    def _verts(self, frames, i):
        return self._cache[i] if self._cache is not None \
            else self._resolve(frames, i)

    def setup(self, ax, frames):
        from matplotlib.collections import PolyCollection
        self.collection = PolyCollection(self._verts(frames, 0),
                                         **self.kwargs)
        ax.add_collection(self.collection, autolim=False)
        return [self.collection]

    def update(self, i, frames):
        self.collection.set_verts(self._verts(frames, i))
        return [self.collection]


class AnimationText:
    """Animated per-entity text at the entity positions — labels beside
    markers. For numbers INSIDE markers use
    ``AnimationScatter(label=True)`` instead (it occludes correctly);
    for per-frame text use ``AnimationScoreboard``.

    Strings come from animate's ``label=`` and are constant per entity
    (one label per entity per animation, shared with
    ``AnimationScatter(label=True)``).

    Parameters
    ----------
    ids : list, optional
        Entity ids this layer draws. None draws every entity.
    dx, dy : float, default 0
        Nudge in points, display space — for placing labels beside
        markers (composes correctly with vertical pitches).
    vectorized : bool, default False
        Draw glyph outlines in one collection instead of Text artists:
        subpixel motion in lockstep with markers, at the cost of font
        hinting at small sizes. Glyphs are ink-centred on the (nudged)
        position, so ``ha``/``va`` do not apply.
    ax : matplotlib.axes.Axes, optional
        Draw on this axes instead of the one animate draws on — for
        several pitches in one figure (see ``animate(ax=)``).
    **kwargs
        Text styling: ``fontsize``, ``color``, ``ha``/``va``,
        ``fontweight``, ``alpha``; unset values fall back to rcParams.

    Examples
    --------
    >>> AnimationText(ids=home, dy=-10, color='black', fontsize=8)
    """

    def __init__(self, ids=None, dx=0, dy=0, vectorized=False, ax=None,
                 **kwargs):
        self.ids = ids
        self.dx = dx
        self.dy = dy
        self.vectorized = vectorized
        self.ax = ax
        self.kwargs = kwargs

    def _offset_transform(self, ax):
        if self.dx or self.dy:
            return transforms.offset_copy(ax.transData, fig=ax.figure,
                                          x=self.dx, y=self.dy, units='points')
        return ax.transData

    def setup(self, ax, frames):
        sel = frames.select(self.ids)
        self._xy = frames.positions(sel)
        labels = frames.attr('label', sel)
        if labels is None:
            raise ValueError('AnimationText needs label= passed to animate().')
        if self.vectorized:
            return self._setup_paths(ax, frames, labels)
        # clip_on so off-pitch labels vanish like clipped scatter markers do,
        # instead of drawing on the figure margin. va='center_baseline', not
        # 'center': 'center' centres the font layout box, whose descender
        # space digits never use, so numbers sit ~0.12em high in the circle;
        # 'center_baseline' ink-centres digit strings exactly (measured 0px)
        kwargs = {'horizontalalignment': 'center',
                  'verticalalignment': 'center_baseline', 'clip_on': True,
                  **normalize_kwargs(self.kwargs, Text)}
        if self.dx or self.dy:
            kwargs['transform'] = self._offset_transform(ax)
        self.texts = [ax.text(0, 0, str(lab), **kwargs) for lab in labels]
        return self.update(0, frames)

    def _setup_paths(self, ax, frames, labels):
        from matplotlib.collections import PathCollection
        kwargs = dict(self.kwargs)
        # glyphs built at size 100 for outline precision, scaled to points
        # via sizes= (sqrt(sizes) * dpi/72 at draw time, like markers)
        prop, fontsize = _font_kwargs(kwargs)
        color = kwargs.pop('color', kwargs.pop('c', plt.rcParams['text.color']))
        for key in ('ha', 'horizontalalignment', 'va', 'verticalalignment'):
            kwargs.pop(key, None)              # ink-centred: no alignment
        paths = _ink_centred_glyphs(labels, prop)
        self.collection = PathCollection(
            paths, sizes=np.full(len(paths), (fontsize / 100) ** 2),
            facecolors=color, edgecolors='none',
            offsets=self._xy[0],
            offset_transform=self._offset_transform(ax),
            transform=transforms.IdentityTransform(),
            **{'zorder': 3, **kwargs})        # Text's own zorder
        ax.add_collection(self.collection, autolim=False)
        return [self.collection]

    def update(self, i, frames):
        if self.vectorized:
            self.collection.set_offsets(self._xy[i])
            return [self.collection]
        for text, (x, y) in zip(self.texts, self._xy[i]):
            if np.isfinite(x) and np.isfinite(y):
                text.set_position((x, y))
                text.set_visible(True)
            else:
                text.set_visible(False)
        return self.texts


@writers.register('mplsoccer_gif')
class GifWriter(PillowWriter):
    """The recommended GIF writer: matplotlib's PillowWriter with one
    256-colour palette for the whole clip and no dithering. Flat
    regions (pitches, heatmap bands) stay flat instead of grainy, and
    because every frame shares the palette the file stores only the
    pixels that change between frames — 3-4x smaller than a palette
    per frame. The palette is built from a sample of frames across the
    clip. The colours that cover most of it stay exact; one that appears
    only briefly may land on its nearest neighbour. Registered as
    ``'mplsoccer_gif'``, so
    ``anim.save('clip.gif', writer='mplsoccer_gif')`` takes the frame
    rate from the animation. GIF holds every frame in memory until the
    end; for long clips or the smallest files save an mp4 instead,
    e.g. ``anim.save('clip.mp4', writer=FFMpegWriter(fps=25))`` from
    ``matplotlib.animation`` (needs ffmpeg installed), which is about
    20x smaller again.

    Parameters
    ----------
    fps : int, default 5
        Frames per second of the file. When passing an instance, give
        the clip's rate yourself (the same ``fps`` as ``animate``);
        passing the name ``'mplsoccer_gif'`` to ``anim.save`` instead
        uses the animation's rate. Above 50 some frames are left out,
        because browsers slow down a GIF that changes faster than that.
    metadata : dict, optional
        Written to the file, e.g. ``{'title': 'Clip'}``. ``codec`` and
        ``bitrate`` are accepted for matplotlib compatibility but GIF
        does not use them.

    Examples
    --------
    >>> anim.save('clip.gif', writer='mplsoccer_gif', dpi=80)
    >>> anim.save('clip.gif', writer=GifWriter(fps=25), dpi=80)
    """

    palette_samples = 12

    def _supports_transparency(self):
        # tell Animation.save to composite translucent figure colours
        # onto the background: the quantised GIF has no alpha channel
        return False

    def _palette(self):
        """One palette for the whole clip, as an image."""
        from PIL import Image
        step = max(1, len(self._frames) // self.palette_samples)
        sample = [frame.convert('RGB') for frame in self._frames[::step]]
        width, height = sample[0].size
        sheet = Image.new('RGB', (width, height * len(sample)))
        for k, frame in enumerate(sample):
            sheet.paste(frame, (0, k * height))
        palette = sheet.quantize(colors=256, dither=Image.Dither.NONE)
        # its entries are averages, which makes a white figure light grey, so
        # keep the most common colours exact. Pillow looks a colour up in
        # steps of 4, i.e. from the corner below it, so every entry that is
        # as near to that corner has to become the colour too
        entries = np.array(palette.getpalette()).reshape(-1, 3)
        common = sorted(sheet.getcolors(sheet.width * sheet.height))[-16:]
        for _, colour in common:               # the most common one last
            above = np.array(colour) % 4
            gap = ((entries - (colour - above)) ** 2).sum(axis=1)
            entries[gap <= max(gap.min(), (above ** 2).sum())] = colour
        palette.putpalette(entries.astype(np.uint8).tobytes())
        return palette

    def _timing(self):
        """The positions of the frames to keep and the milliseconds each of
        them shows. GIF counts in hundredths of a second: rounding when each
        frame starts keeps the speed, rounding how long it shows would not."""
        starts = np.arange(len(self._frames) + 1) * 100 / self.fps
        starts = np.round(starts).astype(int)
        # browsers show anything under 2 hundredths for 10 of them
        keep = [0]
        for k in range(1, len(self._frames)):
            if starts[k] - starts[keep[-1]] >= 2:
                keep.append(k)
        shows = np.diff(starts[[*keep, -1]])
        return keep, (np.maximum(shows, 2) * 10).tolist()

    def finish(self):
        from PIL import Image
        palette = self._palette()
        keep, durations = self._timing()
        self._frames = [self._frames[k].convert('RGB')
                        .quantize(palette=palette, dither=Image.Dither.NONE)
                        for k in keep]
        self._frames[0].save(
            self.outfile, save_all=True, append_images=self._frames[1:],
            duration=durations, loop=0, optimize=True)


# ---------------------------------------------------------------- driver

def _build(pitch, data, frame, layers, x, y, ids, label, draw_kws, ax):
    """Shared setup for animate: ingest, flip, draw, set up the layers."""
    block = Frames.from_columns(data, frame=frame, x=x, y=y, ids=ids,
                                attrs={'label': label})
    if pitch.vertical:                       # the ONLY pitch-aware step
        block.xy = np.ascontiguousarray(block.xy[..., ::-1])
        block.swapped = True

    if ax is None:
        draw_kws = dict(draw_kws or {})
        if draw_kws.get('nrows', 1) != 1 or draw_kws.get('ncols', 1) != 1:
            raise ValueError('for several pitches draw them first with '
                             'pitch.draw(nrows=, ncols=) and pass ax= '
                             '(see animate(ax=)).')
        fig, ax = pitch.draw(**draw_kws)
    elif draw_kws:
        raise ValueError('draw_kws= are for pitch.draw; with ax= the pitch '
                         'is already drawn.')
    else:
        fig = ax.figure.figure               # the whole one of a subfigure
    for layer in layers:                     # expensive, once, before setup
        pre = getattr(layer, 'precompute', None)
        if pre is not None:
            pre(block)
    # a layer's own ax= wins over the figure-level one (several pitches)
    artists = [a for layer in layers
               for a in layer.setup(getattr(layer, 'ax', None) or ax, block)]
    # the layout engine re-runs each time the figure is rendered (saving
    # renders every frame) and would move the axes as artists move, so
    # the animated artists must not take part in the layout
    for artist in artists:
        artist.set_in_layout(False)
    return fig, block, artists


def _covered(artists):
    """Whether anything that is not animated is drawn over the artists: the
    pitch lines over a surface, a legend, a text, an inset."""
    for ax in {artist.axes for artist in artists}:
        area = ax.bbox.padded(-1)            # the axes next to it may touch
        own = [artist for artist in artists if artist.axes is ax]
        for parent, animated in ((ax, own), (ax.figure, [ax])):
            children = sorted(parent.get_children(),
                              key=lambda child: child.get_zorder())
            # the ticks and the spines lie on the edge of the axes, where the
            # artists end (and a pitch has no grid lines)
            children = [child for child in children
                        if child is not parent.patch and child.get_visible()
                        and not isinstance(child, (Axis, Spine))]
            first = next((k for k, child in enumerate(children)
                          if child in animated), len(children))
            for child in children[first:]:
                if child in animated:
                    continue
                box = child.get_tightbbox()
                # an artist without anything to draw, such as a title that
                # is not set, has no box or an infinite one
                if (box is not None and np.isfinite(box.extents).all()
                        and box.overlaps(area)):
                    return True
    return False


def _settle_layout(fig):
    """Run the layout of a figure until its axes stay put. With a title each
    run of the tight layout gets them only half of the way, so the pitch
    would slide during the first frames."""
    engine = fig.get_layout_engine()
    if engine is None:
        return
    positions = None
    for _ in range(50):                      # it takes about 20
        engine.execute(fig)
        previous = positions
        positions = np.array([ax.get_position().bounds for ax in fig.axes])
        if previous is not None and np.allclose(positions, previous,
                                                rtol=0, atol=1e-7):
            break


def animate(pitch, data, frame, layers, x='x', y='y', ids=None,
            label=None, fps=25, draw_kws=None, ax=None, blit=None):
    """Animate tracking data on a pitch.

    Takes LONG-FORM tracking data — one row per entity (player / ball /
    referee) per frame — and a
    list of layers saying what to draw. Pass exactly the rows you want
    animated: slice a clip with pandas first, e.g.
    ``df[df['frame'].between(a, b)]``.

    Parameters
    ----------
    pitch : mplsoccer.Pitch or mplsoccer.VerticalPitch
        Draws the pitch and owns the coordinate space; use the
        pitch_type that matches your data provider.
    data : pandas.DataFrame
        Long-form tracking data. Extra per-frame columns (orientation,
        velocity components, is_detected, ...) need no declaring here —
        a layer names the column directly, e.g.
        ``AnimationScatter(rotation='o')``, and it is read lazily.
    frame : str or list of str
        WHEN each row happens: rows sharing a value belong to the same
        animation frame. Frames play in sorted order of the values
        (numbers numerically, strings alphabetically — so prefer
        numeric or datetime keys). Use a single column when it uniquely
        numbers moments across the whole dataframe (soccer providers
        number frames once per match). Use a list when numbering
        RESTARTS, so no single column is unique: ``['period', 'frame']``
        if a provider restarts each half, ``['match_id', 'frame']`` for
        several matches concatenated, or NFL Big Data Bowl's
        ``['gameId', 'playId', 'frameId']`` — where a *play* is one
        snap-to-whistle passage (not a player!) and ``frameId``
        restarts at 1 in every one. Rows that share a frame key and an
        entity raise, pointing at the list form.
    layers : list
        What to draw: AnimationScatter, AnimationTrail, AnimationLines, AnimationSurface,
        AnimationArrows, AnimationHull, AnimationPolygon, AnimationScoreboard,
        AnimationFollow, AnimationText. Stack order comes from each layer's
        ``zorder``. The same layers can be used in several animations.
    x, y : str, default 'x' and 'y'
        Coordinate columns, in the pitch's coordinate system.
    ids : str, optional
        WHICH entity (player / ball / referee) each row belongs to; with
        ``frame`` it locates every row, like
        ``data.pivot(index=frame, columns=ids)``. A missing
        (frame, ids) pair is simply not drawn — substitutions, red
        cards, tracking gaps. A row without an id raises: name it first,
        e.g. ``df['nflId'].astype(object).fillna('ball')`` for the football
        in NFL Big Data Bowl data. If omitted, rows are matched by ROW ORDER:
        the dataframe must be sorted by frame, and every frame must
        have the same rows in the same order (entity ids are then the
        row positions 0, 1, 2, ...). Differing counts or unsorted
        frames raise, telling you to sort or to pass ids=.
    label : str or mapping, optional
        One constant string per ENTITY (jersey number, name) — it
        attaches to ``ids``, not to frames. A column name reads each
        entity's first row (Big Data Bowl-style data, constants
        inline). When labels live in a separate players table
        (fast-forward, SkillCorner, StatsBomb), pass a mapping keyed by
        entity id instead — a dict or pandas Series, e.g.
        ``dict(zip(players['player_id'], players['jersey_number']))``.
        Entities missing from a mapping get no label (the ball,
        naturally absent from lineups); a mapping matching NO entities
        raises, pointing out id/key dtype mismatches. Used by
        ``AnimationScatter(label=True)`` and ``AnimationText``; for text that
        changes per frame use ``AnimationScoreboard``.
    fps : int, default 25
        Playback rate; use the data's native frame rate. Saving with
        ``writer='mplsoccer_gif'`` reuses it.
    draw_kws : dict, optional
        Passed to ``pitch.draw``, e.g. ``{'figsize': (8, 5.5)}``.
    ax : matplotlib.axes.Axes, optional
        An axes the pitch is ALREADY drawn on (``pitch.draw(ax=ax)``,
        ``pitch.grid``, your own layout). The layers animate onto it;
        their artists are excluded from the figure's layout engine
        (tight or constrained layout re-runs on every render and would
        otherwise move the axes as they move), and the figure is
        otherwise left alone — add titles, legends and static artists
        before or after calling. For several pitches in one figure,
        draw them all first (``pitch.draw(ncols=2)``), pass one here
        and point the other layers at theirs with the layer's own
        ``ax=``; one animation then drives every pitch, so saving and
        the notebook player just work.
    blit : bool, optional
        Whether live playback redraws only the animated artists over a
        cached background (fast) rather than the whole figure. Default:
        on, unless a layer moves the view (``AnimationFollow``), whose
        cached background would go stale, or something else is drawn
        above a layer (the pitch lines above a surface, a legend, a
        text), which blitting would paint over. Saving and the notebook
        player always render whole frames.

    Returns
    -------
    fig, anim : matplotlib Figure and FuncAnimation
        Save with ``anim.save('clip.gif', writer='mplsoccer_gif',
        dpi=80)``; for one frame, ``anim._draw_frame`` is private, so
        draw it yourself: ``layer.update(i, frames)`` is random-access
        (see the Notes).

    Notes
    -----
    In Jupyter the bare return displays only a static first frame. To
    get an interactive player, set once per notebook::

        plt.rcParams['animation.html'] = 'jshtml'

    then UNPACK the return and end the cell with the animation object
    alone — ``fig, anim = animate(...)`` then ``anim`` as the last
    line. (Ending the cell with the un-unpacked ``animate(...)`` call
    shows a tuple, which never renders as a player.) The first display
    renders every frame, so long clips take a while to appear. Keep a reference to ``anim`` (an
    unreferenced animation is garbage-collected), and note embedded
    players are capped by ``rcParams['animation.embed_limit']``
    (20 MB) — save long clips to a file instead; GIF writers hold every
    frame in memory, so very long clips are better saved as mp4 with
    ``matplotlib.animation.FFMpegWriter``.

    User callables ``(frames, i)`` (lines, polygons, surfaces, the
    camera target, scoreboard text) receive the 0-based frame position
    ``i`` and the ingested clip: ``frames.xy`` (n_frames, n_entities, 2)
    positions in the drawn axes' coordinates (already swapped on a
    vertical pitch), ``frames.frame_index`` the source frame keys in
    play order and ``frames.entity_index`` the entity ids. Geometry a
    callable returns is in the data's own coordinates; the layer swaps
    it, so do not build it from ``frames.xy`` on a vertical pitch.

    Examples
    --------
    >>> import pandas as pd
    >>> from mplsoccer import Pitch, animate, AnimationScatter
    >>> df = pd.DataFrame({'frame': [0, 0, 1, 1],
    ...                    'player': ['a', 'b', 'a', 'b'],
    ...                    'jersey': [7, 9, 7, 9],
    ...                    'x': [30., 60., 32., 61.],
    ...                    'y': [20., 40., 22., 40.]})
    >>> pitch = Pitch(pitch_type='statsbomb')
    >>> fig, anim = animate(pitch, df, frame='frame', x='x', y='y',
    ...                     ids='player', label='jersey',
    ...                     layers=[AnimationScatter(ids=['a', 'b'], s=280,
    ...                                              color='red', ec='black',
    ...                                              label=True,
    ...                                              labelcolor='white')])
    >>> # anim.save('clip.gif', writer='mplsoccer_gif', dpi=80)
    """
    fig, block, artists = _build(pitch, data, frame, layers,
                                 x, y, ids, label, draw_kws, ax)
    # a layer holds the artists of its latest setup: keep copies, so that
    # reusing the layers in another animation leaves this one's in place
    layers = [copy.copy(layer) for layer in layers]

    def _on_draw(event):
        # blitting paints the artists over everything else, and a legend or
        # a text may be added after animate() has returned
        nonlocal blit
        if blit and not fig.canvas.is_saving() and _covered(artists):
            blit = False
            _settle_layout(fig)

    if blit is None:
        blit = (all(getattr(layer, 'blit_safe', True) for layer in layers)
                and not _covered(artists))
        fig.canvas.mpl_connect('draw_event', _on_draw)

    def _init():
        # whole frames follow, except when blitting: then the artists are
        # drawn over the figure as it is, so the axes have to stay there
        if not blit or fig.canvas.is_saving():
            _settle_layout(fig)
        return artists if blit else []

    def _update(i):
        changed = [a for layer in layers for a in layer.update(i, block)]
        if blit:
            return changed
        # with nothing to blit matplotlib redraws the whole figure, which
        # skips the artists that blitting has marked as animated
        for artist in changed:
            artist.set_animated(False)
        return []

    anim = FuncAnimation(fig, _update, frames=block.n_frames,
                         init_func=_init, interval=1000 / fps, blit=blit)
    return fig, anim
