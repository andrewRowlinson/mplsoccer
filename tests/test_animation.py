"""Tests for mplsoccer.animation: ingestion, the layers' per-frame
updates, channel-mapped styling, live playback, saving and animating onto an
existing axes."""
import io
import re

import numpy as np
import pandas as pd
import pytest
from matplotlib.animation import writers
from matplotlib.colors import Normalize, to_rgb
from matplotlib.transforms import offset_copy
import matplotlib.pyplot as plt

from mplsoccer import (Pitch, VerticalPitch, animate, AnimationScatter,
                       AnimationTrail, AnimationArrows, AnimationSurface,
                       AnimationText, AnimationFollow, AnimationScoreboard,
                       AnimationLines, AnimationPolygon, AnimationHull,
                       GifWriter, arrowhead_marker, halfcircle_marker)
from mplsoccer.animation import Frames
from mplsoccer.soccer.dimensions import valid, size_varies

N_FRAMES, N_ENT = 12, 4
IDS = [f'p{e}' for e in range(N_ENT)]


@pytest.fixture
def df():
    rows = [{'frame': f, 'player': f'p{e}', 'jersey': e + 1,
             'x': 20. + f * 3 + e * 5, 'y': 10. + e * 10 + f,
             'speed': float(e + f), 'size': 50. + 20 * e,
             'o': f / 10 + e, 'width': 0.5 + e, 'u': 1.0, 'v': 0.5}
            for f in range(N_FRAMES) for e in range(N_ENT)]
    data = pd.DataFrame(rows)
    # p3 disappears halfway (a substitution / tracking gap)
    data.loc[(data.frame >= 6) & (data.player == 'p3'), ['x', 'y']] = np.nan
    return data


@pytest.fixture(autouse=True)
def close_figures():
    yield
    plt.close('all')


def run(pitch, df, layers, frames=(0, 5, 11), **kwargs):
    kwargs.setdefault('label', 'jersey')
    fig, anim = animate(pitch, df, frame='frame', x='x', y='y',
                        ids='player', layers=layers, **kwargs)
    for i in frames:
        anim._draw_frame(i)
    # blitting marks the layer artists animated, which a plain canvas
    # draw skips; saving renders them, so draw-time errors surface
    fig.savefig(io.BytesIO())
    return layers


# ---------------------------------------- the same picture as the static pitch

SQUAD = ['p2', 'bench', 'p0', 'p3', 'p1']        # 'bench' is not in the data
STYLE = pd.DataFrame({'color': ['red', 'green', 'blue', 'orange', 'purple'],
                      'area': [500, 700, 300, 600, 400],
                      'edge': [1, 5, 3, 2, 4],
                      'number': ['3\nCB', '', '10', '7', 'GK']}, index=SQUAD)
MARKERS = {'s': list(STYLE.area), 'color': list(STYLE.color), 'ec': 'black',
           'lw': list(STYLE.edge)}
NUMBERS = {'label': True, 'labelcolor': 'white', 'fontsize': 12}
SPEED = {'cmap': 'plasma', 'vmin': 0, 'vmax': 12}
BACK_LINE = ['p2', 'p3', 'p0', 'p1']
SHAPES = {i: np.array([[10, 10], [60 + i, 12], [30, 60 - 3 * i]])
          for i in range(0, N_FRAMES, 2)}        # nothing in the odd frames
GRIDS = np.random.default_rng(1).random((N_FRAMES, 4, 6))
EXTENT = (10, 90, 10, 70)
CAMERA = np.linspace(40, 60, N_FRAMES)


def _clip():
    """A clip in which every column changes from frame to frame. p3 is
    substituted, nobody is seen in the last frame, some values of p0 are
    missing and the rows are in no order."""
    rng = np.random.default_rng(0)
    clip = pd.DataFrame({'frame': np.repeat(np.arange(N_FRAMES), N_ENT),
                         'player': IDS * N_FRAMES})
    e = clip.player.str[1].astype(int)
    noise = rng.uniform(0, 5, (2, len(clip)))
    clip['x'] = 15. + 20 * e + clip.frame + noise[0]
    clip['y'] = 15. + 25 * (e % 2) + 10 * (e // 2) + noise[1]
    for column, high in {'speed': 10, 'size': 600, 'o': 360, 'width': 6,
                         'u': 12, 'v': -12}.items():
        clip[column] = high * rng.uniform(1 / 6, 1, len(clip))
    clip.loc[clip.frame == 11, ['x', 'y']] = np.nan
    clip.loc[(clip.player == 'p0') & (clip.frame % 3 == 2),
             ['speed', 'size', 'o']] = np.nan
    clip = clip[(clip.player != 'p3') | (clip.frame < 6)]
    return clip.sample(frac=1, random_state=0)


def _rows(clip, i, *needed):
    """What a user passes to the static methods for frame i: the players in
    the order of SQUAD, without those that have no position or value."""
    rows = STYLE.join(clip[clip.frame == i].set_index('player'))
    return rows.dropna(subset=['x', 'y', *needed])


def _write_numbers(pitch, ax, rows, **kwargs):
    for x, y, number in zip(rows.x, rows.y, rows.number):
        pitch.text(x, y, number, ha='center', va='center_baseline',
                   fontsize=12, clip_on=True, ax=ax, **kwargs)


def _markers(pitch, ax, clip, i):
    rows = _rows(clip, i)
    pitch.scatter(rows.x, rows.y, s=rows.area, c=list(rows.color),
                  ec='black', lw=rows.edge, ax=ax)


def _numbers(pitch, ax, clip, i):
    _markers(pitch, ax, clip, i)
    _write_numbers(pitch, ax, _rows(clip, i), color='white')


def _hue(pitch, ax, clip, i):
    rows = _rows(clip, i, 'speed', 'size')
    pitch.scatter(rows.x, rows.y, s=rows['size'], c=rows.speed, **SPEED, ax=ax)


def _hue_and_numbers(pitch, ax, clip, i):
    _hue(pitch, ax, clip, i)
    _write_numbers(pitch, ax, _rows(clip, i, 'speed', 'size'), color='white')


def _rotated(pitch, ax, clip, i):
    rows = _rows(clip, i, 'o')
    pitch.scatter(rows.x, rows.y, s=rows.area, c=list(rows.color),
                  ec='black', lw=rows.edge, rotation_degrees=rows.o,
                  marker=arrowhead_marker, ax=ax)
    _write_numbers(pitch, ax, rows, color='white')


def _names_beside(pitch, ax, clip, i):
    beside = offset_copy(ax.transData, ax.figure, 20, -10, units='points')
    _write_numbers(pitch, ax, _rows(clip, i), transform=beside)


def _arrows(pitch, ax, clip, i):
    rows = _rows(clip, i)
    if len(rows):
        pitch.arrows(rows.x, rows.y, rows.x + rows.u, rows.y + rows.v,
                     color=list(rows.color), width=6, ax=ax)


def _trail(pitch, ax, clip, i, by_speed=False):
    needed = ['speed'] if by_speed else []
    for k in range(1, 5):                      # the oldest segment first
        old = _rows(clip, i - 5 + k)
        new = _rows(clip, i - 4 + k, *needed)
        for player in new.index[new.index.isin(old.index)]:
            a, b = old.loc[player], new.loc[player]
            color = (plt.get_cmap('plasma')(b.speed / 12) if by_speed
                     else 'red')
            pitch.plot([a.x, b.x], [a.y, b.y], color=color, alpha=0.8 * k / 4,
                       lw=b.width if by_speed else 4, zorder=1,
                       solid_capstyle='butt', ax=ax)


def _trail_by_speed(pitch, ax, clip, i):
    _trail(pitch, ax, clip, i, by_speed=True)


def _hull(pitch, ax, clip, i):
    rows = _rows(clip, i)
    if len(rows) > 2:
        pitch.polygon(pitch.convexhull(rows.x, rows.y), fc='red', ec='black',
                      alpha=0.4, ax=ax)


def _line_through_players(pitch, ax, clip, i):
    rows = _rows(clip, i).reindex(BACK_LINE)   # a gap breaks the line
    pitch.plot(rows.x, rows.y, c='red', lw=5, zorder=1, ax=ax,
               solid_capstyle='butt')


def _supplied_line(pitch, ax, clip, i):
    if i in SHAPES:
        pitch.plot(*SHAPES[i].T, c='red', lw=5, zorder=1, ax=ax,
                   solid_capstyle='butt')


def _polygon(pitch, ax, clip, i):
    if i in SHAPES:
        pitch.polygon([SHAPES[i]], fc='red', ec='black', alpha=0.4, ax=ax)


def _surface(pitch, ax, clip, i):
    pitch.pcolormesh(GRIDS[i], extent=EXTENT, vmin=0, vmax=1, zorder=0.7,
                     ax=ax)


def _scoreboard(pitch, ax, clip, i):
    ax.text(0.02, 0.98, f'minute {i}', ha='left', va='top', fontsize=20,
            transform=ax.transAxes)


def _camera(pitch, ax, clip, i):
    set_lim = ax.set_ylim if pitch.vertical else ax.set_xlim
    set_lim(CAMERA[i] - 25, CAMERA[i] + 25)


def _blocks(fig, size=8, dpi=80):
    """The figure as it is saved, averaged over blocks of pixels."""
    buffer = io.BytesIO()
    fig.savefig(buffer, format='rgba', dpi=dpi)
    width, height = (fig.get_size_inches() * dpi).round().astype(int)
    pixels = np.frombuffer(buffer.getvalue(), np.uint8).astype(float)
    pixels = pixels.reshape(height // size, size, width // size, size, 4)
    return pixels.mean(axis=(1, 3))


# SAME is for layers that end up as the same matplotlib artist. CLOSE is for
# outlines, which are not hinted like text, and for polygons and images, which
# matplotlib puts on whole pixels: up to 39 of 255 when it is right, and 77 or
# more for a number, an outline or an arrow of the wrong size
SAME, CLOSE = 1, 55


@pytest.mark.parametrize('pitch', [
    Pitch('opta', stripe=True, shade_middle=True),
    VerticalPitch(stripe=True, shade_middle=True)], ids=['wide', 'vertical'])
@pytest.mark.parametrize('layer, static, tolerance', [
    (AnimationScatter(ids=SQUAD, **MARKERS), _markers, SAME),
    (AnimationScatter(ids=SQUAD, **MARKERS, **NUMBERS), _numbers, CLOSE),
    (AnimationScatter(ids=SQUAD, hue='speed', s='size', **SPEED),
     _hue, SAME),
    (AnimationScatter(ids=SQUAD, hue='speed', s='size', **SPEED, **NUMBERS),
     _hue_and_numbers, CLOSE),
    (AnimationScatter(ids=SQUAD, rotation='o', **MARKERS, **NUMBERS),
     _rotated, CLOSE),
    (AnimationText(ids=SQUAD, dx=20, dy=-10, fontsize=12),
     _names_beside, SAME),
    (AnimationText(ids=SQUAD, dx=20, dy=-10, fontsize=12, vectorized=True),
     _names_beside, CLOSE),
    (AnimationArrows(u='u', v='v', ids=SQUAD, color=list(STYLE.color),
                     width=6), _arrows, SAME),
    (AnimationTrail(ids=SQUAD, length=5, color='red', lw=4), _trail, SAME),
    (AnimationTrail(ids=SQUAD, length=5, hue='speed', lw='width', **SPEED),
     _trail_by_speed, SAME),
    (AnimationHull(ids=SQUAD, fc='red', ec='black', alpha=0.4), _hull, CLOSE),
    (AnimationLines(groups=[BACK_LINE], colors='red', lw=5),
     _line_through_players, SAME),
    (AnimationLines(segments={i: [s] for i, s in SHAPES.items()},
                    colors='red', lw=5), _supplied_line, SAME),
    (AnimationPolygon({i: [s] for i, s in SHAPES.items()}, fc='red',
                      ec='black', alpha=0.4), _polygon, CLOSE),
    (AnimationSurface(GRIDS, extent=EXTENT, vmin=0, vmax=1),
     _surface, CLOSE),
    (AnimationScoreboard([f'minute {i}' for i in range(N_FRAMES)],
                         fontsize=20), _scoreboard, SAME),
    (AnimationFollow(CAMERA, width=50), _camera, SAME)],
    ids=lambda value: getattr(value, '__name__', '').strip('_') or None)
def test_layers_draw_what_the_static_pitch_draws(layer, static, tolerance,
                                                 pitch):
    clip = _clip()
    fig, anim = animate(pitch, clip, frame='frame', ids='player',
                        label=STYLE.number, layers=[layer])
    for i in (8, 2, 11):                       # back in time, and then nobody
        anim._draw_frame(i)
        expected, ax = pitch.draw()
        static(pitch, ax, clip, i)
        assert np.abs(_blocks(fig) - _blocks(expected)).max() < tolerance


# ------------------------------------------------ the same call on every pitch

@pytest.mark.parametrize('cls', [Pitch, VerticalPitch])
@pytest.mark.parametrize('pitch_type', valid)
def test_surface_covers_the_whole_pitch_by_default(pitch_type, cls, df):
    size = {'pitch_length': 105, 'pitch_width': 68}
    pitch = cls(pitch_type, **(size if pitch_type in size_varies else {}))
    fig, anim = animate(pitch, df, frame='frame', ids='player',
                        layers=[AnimationSurface(GRIDS, vmin=0, vmax=1)])
    anim._draw_frame(3)
    expected, ax = pitch.draw()
    pitch.pcolormesh(GRIDS[3], vmin=0, vmax=1, zorder=0.7, ax=ax)
    assert np.abs(_blocks(fig) - _blocks(expected)).max() < CLOSE


# what a user works out from the x and y of the players in one frame

def _triangle(x, y, dim):
    return [np.column_stack([x, y])[:3]]


def _ids_of_the_front_three(x, y, dim):
    return [[IDS[k] for k in np.argsort(-x)[:3]]]


def _distance_from_p1(x, y, dim):
    xmin, xmax, ymin, ymax = dim.pitch_extent
    grid_x, grid_y = np.meshgrid(np.linspace(xmin, xmax, 12),
                                 np.linspace(ymin, ymax, 8))
    return np.hypot(grid_x - x[1], grid_y - y[1])


def _x_of_p1(x, y, dim):
    return x[1]


def _text_about_p1(x, y, dim):
    return f'{dim.right - x[1]:.1f} from the goal line'


@pytest.mark.parametrize('pitch', [Pitch('opta'), VerticalPitch()],
                         ids=['wide', 'vertical'])
@pytest.mark.parametrize('layer, work_out', [
    (lambda function: AnimationLines(segments=function, lw=5), _triangle),
    (lambda function: AnimationLines(groups=function, lw=5),
     _ids_of_the_front_three),
    (AnimationPolygon, _triangle),
    (AnimationSurface, _distance_from_p1),
    (lambda function: AnimationFollow(function, width=50), _x_of_p1),
    (AnimationScoreboard, _text_about_p1)],
    ids=['segments', 'groups', 'polygon', 'surface', 'camera', 'text'])
def test_functions_get_the_coordinates_of_the_data(layer, work_out, pitch):
    clip = _clip()
    table = clip.pivot(index='frame', columns='player')

    def from_frames(frames, i):
        return work_out(*frames.xy[i].T, frames.pitch.dim)

    def from_the_data(frames, i):
        return work_out(table['x'].loc[i].to_numpy(),
                        table['y'].loc[i].to_numpy(), pitch.dim)

    pictures = []
    for function in (from_frames, from_the_data):
        fig, anim = animate(pitch, clip, frame='frame', ids='player',
                            layers=[layer(function)])
        anim._draw_frame(2)
        pictures.append(_blocks(fig))
    assert np.array_equal(*pictures)


# ---------------------------------------------------------------- the layers

@pytest.mark.parametrize('pitch', [Pitch(), VerticalPitch()])
def test_scatter_channels_plain(pitch, df):
    layer, = run(pitch, df, [AnimationScatter(ids=IDS, s='size', hue='speed',
                                              cmap='viridis')])
    coll = layer.collection
    # frame 11 was drawn last: colours and sizes follow the channels
    assert np.allclose(np.ma.filled(coll.get_array(), np.nan),
                       df.loc[df.frame == 11, 'speed'].to_numpy())
    assert np.allclose(coll.get_sizes(), [50, 70, 90, 110])
    # the norm spans every frame, not just the first
    assert coll.norm.vmin == 0 and coll.norm.vmax == N_ENT - 1 + N_FRAMES - 1


def test_scatter_c_stays_a_literal_colour(df):
    layer, = run(Pitch(), df, [AnimationScatter(ids=IDS, c='red')])
    assert layer.collection.get_array() is None
    assert np.allclose(layer.collection.get_facecolor()[0], (1, 0, 0, 1))


def test_scatter_hue_overrides_color(df):
    layer, = run(Pitch(), df, [AnimationScatter(ids=IDS, color='red',
                                                hue='speed')])
    assert layer.collection.get_array() is not None


@pytest.mark.parametrize('rotation', [None, 'o'])
def test_scatter_channels_labelled(rotation, df):
    layer, = run(Pitch(), df, [AnimationScatter(ids=IDS, label=True,
                                                rotation=rotation, s='size',
                                                hue='speed', vmin=0, vmax=20,
                                                labelcolor='white')])
    coll = layer.collection
    faces = coll.get_facecolor()
    assert len(faces) == 2 * N_ENT             # marker then glyph per entity
    assert np.allclose(faces[1::2], (1, 1, 1, 1))  # glyphs keep labelcolor
    expected = layer._hue.cmap(layer._hue.norm(
        df.loc[df.frame == 11, 'speed'].to_numpy()))
    assert np.allclose(faces[0::2], expected)
    assert np.allclose(coll.get_sizes()[0::2], [50, 70, 90, 110])


@pytest.mark.parametrize('kwargs', [{}, {'label': True}, {'rotation': 'o'}])
def test_scatter_paths_share_scatter_defaults_and_aliases(kwargs, df):
    # the same styling means the same thing whichever path draws it
    layer, = run(Pitch(), df, [AnimationScatter(ids=IDS, color='red',
                                                edgecolors='black',
                                                linewidths=3, **kwargs)])
    coll = layer.collection
    assert np.allclose(np.asarray(coll.get_edgecolor())[0], (0, 0, 0, 1))
    assert np.asarray(coll.get_linewidth())[0] == 3
    with pytest.raises(TypeError, match='aliases'):
        run(Pitch(), df, [AnimationScatter(ids=IDS, ec='k', edgecolor='r',
                                           **kwargs)])


def test_scatter_per_entity_colours_with_label(df):
    layer, = run(Pitch(), df, [AnimationScatter(ids=IDS, label=True,
                                                color=['r', 'g', 'b', 'k'],
                                                labelcolor='white')])
    faces = layer.collection.get_facecolor()
    assert np.allclose(faces[0], (1, 0, 0, 1)) and np.allclose(faces[2], (0, 0.5, 0, 1))
    assert np.allclose(faces[1::2], (1, 1, 1, 1))


def test_scatter_facecolor_keeps_label_colour(df):
    layer, = run(Pitch(), df, [AnimationScatter(ids=IDS, label=True,
                                                facecolor='red',
                                                labelcolor='white')])
    assert np.allclose(layer.collection.get_facecolor()[1], (1, 1, 1, 1))


def test_scatter_path_markers_are_normalised_like_string_markers(df):
    # a Path marker goes through MarkerStyle, so s= means the same size
    layer, = run(Pitch(), df, [AnimationScatter(ids=IDS, rotation='o',
                                                marker=halfcircle_marker)])
    assert layer._marker.get_extents().width == pytest.approx(1.0)


def _per_marker(values):
    """A collection's colours, widths or sizes as one row per marker
    (matplotlib has no rows for the colour 'none')."""
    values = np.asarray(values)
    if len(values) == 0:
        return np.zeros((N_ENT, 4))
    return np.broadcast_to(values, (N_ENT, *values.shape[1:]))


@pytest.mark.parametrize('kwargs', [{'label': True}, {'rotation': 'o'}])
@pytest.mark.parametrize('style', [
    {'color': 'red', 'ec': 'none'},
    {'fc': 'none', 'ec': 'red'},
    {'color': 'red', 'fc': 'white'},           # hollow: color is the edge
    {'hue': 'speed'},                          # edges follow the face
    {'hue': 'speed', 'ec': 'black'},
    {'hue': 'gaps', 'alpha': 0.5},             # no value: not drawn
    {'color': ['r', 'g', 'b', 'k'], 'alpha': [0.2, 0.4, 0.6, 0.8]},
    {'color': 'red', 'lw': [1, 2, 3, 4], 's': [10, 20, 30, 40]},
    {'color': 'red', 'marker': 'x'}])
def test_scatter_paths_resolve_styling_as_plain_markers_do(style, kwargs, df):
    data = df.assign(gaps=df.speed.where(df.player != 'p0'))
    plain, paths = run(Pitch(), data, [AnimationScatter(ids=IDS, **style),
                                       AnimationScatter(ids=IDS, **style,
                                                        **kwargs)])
    step = 2 if 'label' in kwargs else 1       # a glyph follows each marker
    for prop in ('facecolor', 'edgecolor', 'linewidth', 'sizes'):
        expected = getattr(plain.collection, f'get_{prop}')()
        drawn = getattr(paths.collection, f'get_{prop}')()[::step]
        assert np.allclose(drawn, _per_marker(expected)), prop


def test_scatter_alpha_applies_to_labels_too(df):
    layer, = run(Pitch(), df, [AnimationScatter(ids=IDS, label=True,
                                                color='red', alpha=0.5,
                                                labelcolor='white')])
    assert np.allclose(layer.collection.get_facecolor()[:2],
                       [(1, 0, 0, 0.5), (1, 1, 1, 0.5)])


@pytest.mark.parametrize('style', [{'lw': [1, 6]}, {'ec': ['red', 'blue']},
                                   {'c': [1, 2]},
                                   {'hue': 'speed', 'lw': [1, 6]}])
def test_scatter_styles_a_player_missing_from_the_first_frame(style, df):
    # two players, as matplotlib has a special case for three or four
    late = df.copy()
    late.loc[(late.player == 'p1') & (late.frame < 2),
             ['x', 'y', 'speed']] = np.nan
    expected, drawn = (run(Pitch(), data, [AnimationScatter(
        ids=['p0', 'p1'], **style)])[0].collection for data in (df, late))
    for prop in ('facecolor', 'edgecolor', 'linewidth'):
        assert np.allclose(getattr(drawn, f'get_{prop}')(),
                           getattr(expected, f'get_{prop}')()), prop


def test_scatter_norm_and_vmin_conflict(df):
    with pytest.raises(ValueError, match='norm='):
        run(Pitch(), df, [AnimationScatter(ids=IDS, hue='speed', vmin=0,
                                           norm=Normalize(0, 1))])


@pytest.mark.parametrize('kwargs', [{}, {'label': True}])
def test_hue_limits_left_open_span_the_clip(kwargs, df):
    layer, = run(Pitch(), df, [AnimationScatter(ids=IDS, hue='speed',
                                                norm=Normalize(), **kwargs)])
    assert layer._hue.norm.vmin == 0
    assert layer._hue.norm.vmax == N_ENT - 1 + N_FRAMES - 1


def test_missing_channel_lists_columns(df):
    with pytest.raises(KeyError, match='available columns'):
        run(Pitch(), df, [AnimationScatter(ids=IDS, s='nope')])


def _screen_direction(ax, pitch, x0, y0, x1, y1):
    xy0 = ax.transData.transform(pitch._reverse_if_vertical(np.array([x0]),
                                                            np.array([y0])))
    xy1 = ax.transData.transform(pitch._reverse_if_vertical(np.array([x1]),
                                                            np.array([y1])))
    return np.degrees(np.arctan2(*(xy1 - xy0)[0][::-1]))


def _nose_direction(collection):
    nose = collection.get_paths()[0].vertices[0]      # authored at +y
    return np.degrees(np.arctan2(nose[1], nose[0]))


def _angle_difference(a, b):
    return (a - b + 180) % 360 - 180


@pytest.mark.parametrize('pitch_kwargs', [
    {'pitch_type': 'skillcorner', 'pitch_length': 105, 'pitch_width': 68},
    {'pitch_type': 'statsbomb'}])
@pytest.mark.parametrize('cls', [Pitch, VerticalPitch])
@pytest.mark.parametrize('theta', [0., np.pi / 2, 2.3])
def test_rotation_faces_the_direction_of_motion(cls, pitch_kwargs, theta):
    # the rotation column holds what the pitch's own angle helper returns
    # (degrees clockwise from the direction of play), so inverted y
    # (statsbomb) and vertical pitches leave the marker facing its motion
    pitch = cls(**pitch_kwargs)
    x0, y0 = 50., 40.
    x1, y1 = x0 + 5 * np.cos(theta), y0 + 5 * np.sin(theta)
    degrees, _ = pitch.calculate_angle_and_distance(x0, y0, x1, y1,
                                                    degrees=True)
    data = pd.DataFrame({'frame': [0, 1], 'player': ['a', 'a'],
                         'x': [x0, x1], 'y': [y0, y1], 'o': degrees[0]})
    fig, anim = animate(pitch, data, frame='frame', ids='player',
                        layers=[AnimationScatter(rotation='o')])
    ax = fig.axes[0]
    fig.savefig(io.BytesIO())
    motion = _screen_direction(ax, pitch, x0, y0, x1, y1)
    assert _angle_difference(_nose_direction(ax.collections[-1]),
                             motion) == pytest.approx(0, abs=0.5)


@pytest.mark.parametrize('pitch_type', ['statsbomb', 'opta'])
@pytest.mark.parametrize('cls', [Pitch, VerticalPitch])
@pytest.mark.parametrize('degrees', [0., 90., 215.])
def test_rotation_matches_static_rotation_degrees(cls, pitch_type, degrees):
    # the same number faces the same way in pitch.scatter and animate
    pitch = cls(pitch_type=pitch_type)
    fig, ax = pitch.draw()
    static = pitch.scatter([50.], [40.], rotation_degrees=degrees,
                           marker=arrowhead_marker, ax=ax)
    fig.canvas.draw()
    data = pd.DataFrame({'frame': [0], 'player': ['a'], 'x': [50.],
                         'y': [40.], 'o': [degrees]})
    fig, anim = animate(pitch, data, frame='frame', ids='player',
                        layers=[AnimationScatter(rotation='o')])
    fig.savefig(io.BytesIO())
    animated = fig.axes[0].collections[-1]
    assert _angle_difference(_nose_direction(animated),
                             _nose_direction(static)) == pytest.approx(0, abs=1e-6)


def _drawn(layer):
    """Whether each marker, and each number after its marker, has a place."""
    offsets = np.ma.filled(layer.collection.get_offsets(), np.nan)
    return np.isfinite(offsets).all(axis=1).tolist()


@pytest.mark.parametrize('column', ['o', 'speed', 'size'])
def test_a_missing_value_hides_marker_and_label(column, df):
    data = df.copy()
    data.loc[(data.player == 'p1') & (data.frame == 11), column] = np.nan
    layer, = run(Pitch(), data, [AnimationScatter(
        ids=IDS[:3], rotation='o', hue='speed', s='size', label=True)])
    assert _drawn(layer) == [True, True, False, False, True, True]


@pytest.mark.parametrize('kwargs', [{}, {'label': True}])
def test_plotnonfinite_keeps_the_markers_without_a_hue(kwargs, df):
    # as in ax.scatter: they take the 'bad' colour of the colormap
    data = df.assign(speed=df.speed.where(df.player != 'p1'))
    layer, = run(Pitch(), data, [AnimationScatter(
        ids=IDS[:3], hue='speed', plotnonfinite=True, **kwargs)])
    assert all(_drawn(layer))


@pytest.mark.parametrize('layer', [
    AnimationScatter(hue='speed', cmap='plasma'),
    AnimationScatter(hue='speed', cmap='plasma', label=True),
    AnimationTrail(hue='speed', cmap='plasma')],
    ids=['markers', 'numbers', 'trail'])
def test_colorbar_shows_the_values_of_the_clip(layer, df):
    run(Pitch(), df, [layer])
    bar = plt.colorbar(layer.collection, ax=layer.collection.axes)
    assert (bar.vmin, bar.vmax) == (0, N_ENT - 1 + N_FRAMES - 1)
    assert bar.cmap.name == 'plasma'


def test_a_text_as_label_raises():
    # the name for a legend, as in ax.scatter, would switch the numbers on
    with pytest.raises(ValueError, match='set_label'):
        AnimationScatter(label='Home team')


@pytest.mark.parametrize('n_markers', [1, 2])
def test_markers_glide_between_pixels(n_markers):
    # matplotlib puts plain markers on whole pixels: they would hop
    data = pd.DataFrame([{'frame': f, 'player': p, 'x': 50 + f / 20, 'y': y}
                         for f in range(3)
                         for p, y in enumerate((20, 60)[:n_markers])])
    fig, anim = animate(Pitch(), data, frame='frame', ids='player',
                        layers=[AnimationScatter(s=200)])
    pictures = []
    for i in range(3):                         # a quarter of a pixel each
        anim._draw_frame(i)
        pictures.append(_blocks(fig, size=2))
    assert np.abs(pictures[1] - pictures[0]).max() > 1
    assert np.abs(pictures[2] - pictures[1]).max() > 1


def test_empty_label_draws_nothing(df):
    # entities missing from a label mapping (the ball) get no label
    layers = run(Pitch(), df, [AnimationScatter(ids=IDS, label=True),
                               AnimationText(ids=IDS, vectorized=True)],
                 label={'p0': 7})
    glyphs = layers[0].collection.get_paths()[1::2]
    assert len(glyphs[0].vertices) > 0
    assert all(len(g.vertices) == 0 for g in glyphs[1:])


def test_label_column_uses_the_first_row_of_each_player(df):
    data = df.assign(jersey=df.jersey + 10 * (df.frame > 0))
    layer, = run(Pitch(), data, [AnimationText(ids=['p2', 'bench', 'p0'])])
    assert [t.get_text() for t in layer.texts] == ['3', '', '1']


@pytest.mark.parametrize('label, match', [
    ({0: 7, 1: 9}, 'matched 0 of 4 entities'),       # the ids are strings
    (pd.Series([7, 9], index=['p0', 'p0']), 'duplicate')])
def test_label_mappings_that_cannot_work_raise(label, match, df):
    with pytest.raises(ValueError, match=match):
        run(Pitch(), df, [AnimationText()], label=label)


def test_label_column_with_nan_formats_whole_numbers(df):
    data = df.assign(jersey=df.jersey.where(df.player != 'p0'))
    layer, = run(Pitch(), data, [AnimationText(ids=IDS)])
    assert [t.get_text() for t in layer.texts] == ['', '2', '3', '4']


def test_layers_are_reusable(df):
    layer = AnimationScatter(ids=IDS, rotation='o', marker=halfcircle_marker,
                             s='size', hue='speed', cmap='plasma', vmin=0,
                             vmax=20, color='red', ec='white', lw=3)
    kwargs = dict(layer.kwargs)
    run(Pitch(), df, [layer])
    run(VerticalPitch(), df, [layer])
    assert layer.kwargs == kwargs
    assert layer._hue.cmap.name == 'plasma' and layer._hue.norm.vmax == 20
    assert layer._s is not None


def test_reusing_a_layer_leaves_the_first_animation_playing(df):
    layer = AnimationScatter(ids=['p0'])
    fig, first = animate(Pitch(), df, frame='frame', ids='player',
                         layers=[layer])
    first_collection = layer.collection
    fig, second = animate(Pitch(), df, frame='frame', ids='player',
                          layers=[layer])
    first._draw_frame(5)
    assert np.allclose(first_collection.get_offsets(), (35, 15))
    assert np.allclose(layer.collection.get_offsets(), (20, 10))  # frame 0


@pytest.mark.parametrize('pitch', [Pitch(), VerticalPitch()])
def test_trail_channels(pitch, df):
    length = 5
    layer, = run(pitch, df, [AnimationTrail(ids=IDS, length=length, hue='speed',
                                            cmap='plasma', lw='width',
                                            alpha=0.5)])
    coll = layer.collection
    n_seg = N_ENT * (length - 1)
    assert len(coll.get_segments()) == n_seg
    colors = coll.get_colors()
    assert colors.shape == (n_seg, 4)
    # alpha ramps up to 0.5 at the newest segment within each tail
    assert np.allclose(colors[:length - 1, 3],
                       np.linspace(0, 0.5, length)[1:])
    # widths come from the column at each segment's newer end
    assert np.allclose(coll.get_linewidths()[:length - 1], 0.5)
    assert np.allclose(coll.get_linewidths()[-(length - 1):], 3.5)
    # the vanished entity's segments are NaN (not drawn), not stale
    assert np.isnan(coll.get_segments()[-1]).all()


def test_trail_alpha_ramp_array(df):
    ramp = 0.5 * 0.8 ** np.arange(3)[::-1]
    layer, = run(Pitch(), df, [AnimationTrail(ids=IDS, length=4, alpha=ramp,
                                              color='blue')])
    assert np.allclose(layer.collection.get_colors()[:3, 3], ramp)
    with pytest.raises(ValueError, match='oldest first'):
        run(Pitch(), df, [AnimationTrail(ids=IDS, length=4, alpha=[0.1, 0.2])])


def test_trail_constant_colour_unchanged(df):
    layer, = run(Pitch(), df, [AnimationTrail(ids=IDS, length=4, color='blue',
                                              lw=2)])
    colors = layer.collection.get_colors()
    assert np.allclose(colors[:, :3], (0, 0, 1))
    assert np.allclose(layer.collection.get_linewidths(), 2)


@pytest.mark.parametrize('frame', [['play', 'frame'],
                                   ['game', 'play', 'frame']])
def test_trail_restarts_at_each_play(frame, df):
    plays = pd.concat([df.assign(play=1), df.assign(play=2)]).assign(game=1)
    trail = AnimationTrail(ids=['p0'], length=4)
    fig, anim = animate(Pitch(), plays, frame=frame, ids='player',
                        layers=[trail])
    anim._draw_frame(N_FRAMES + 1)            # play 2, second frame
    drawn = [segment.tolist() for segment in trail.collection.get_segments()
             if len(segment) == 2]
    assert drawn == [[[20, 10], [23, 11]]]    # nothing from play 1


@pytest.mark.parametrize('frame', ['frame', ['period', 'frame']])
@pytest.mark.parametrize('as_key, n_drawn', [
    (lambda n: n, 1),
    (lambda n: n.astype(object), 1),
    (lambda n: 10 * n, 1),                     # every tenth frame
    (lambda n: pd.Timestamp('2026-01-01') + pd.to_timedelta(n, unit='s'), 1),
    (lambda n: pd.to_timedelta(n, unit='s'), 1),
    (lambda n: n.where(n < 6, n - 92), 3),     # a short gap is no cut
    (lambda n: n.map('{:03d}'.format), 3)])    # and text has no distances
def test_trail_stops_where_a_clip_was_cut(as_key, n_drawn, frame, df):
    # the frames 0 to 5 and 100 to 105 of a match
    number = df.frame.where(df.frame < 6, df.frame + 94)
    data = df.assign(frame=as_key(number), period=1)
    trail = AnimationTrail(ids=['p0'], length=4)
    fig, anim = animate(Pitch(), data, frame=frame, ids='player',
                        layers=[trail])
    anim._draw_frame(7)                        # the second one after the cut
    drawn = [segment.tolist() for segment in trail.collection.get_segments()
             if len(segment) == 2]
    assert len(drawn) == n_drawn
    assert drawn[-1] == [[38, 16], [41, 17]]


def test_arrows_match_pitch_arrows_and_survive_a_missing_first_frame(df):
    data = df.copy()
    data.loc[(data.player == 'p1') & (data.frame < 2), ['x', 'y']] = np.nan
    layer, = run(Pitch(), data, [AnimationArrows(u='u', v='v', ids=IDS,
                                                 width=4)])
    quiver = layer.quiver
    assert quiver.units == 'inches' and quiver.width == pytest.approx(4 / 72)
    # the entity absent at frame 0 (p1) has an arrow once it appears
    assert np.isfinite(quiver.XY[1]).all()


@pytest.mark.parametrize('cls', [Pitch, VerticalPitch])
def test_surface_keeps_the_pitch_aspect(cls, df):
    pitch = cls(pitch_type='opta')
    values = np.zeros((N_FRAMES, 8, 12))
    layer, = run(pitch, df, [AnimationSurface(values, extent=(0, 100, 0, 100))])
    assert layer.im.axes.get_aspect() == pytest.approx(pitch.aspect)
    with pytest.raises(ValueError, match='n_frames'):
        run(pitch, df, [AnimationSurface(values[:3], extent=(0, 100, 0, 100))])


@pytest.mark.parametrize('kwargs, limits', [
    ({}, (0, 11)),
    ({'vmin': -5}, (-5, 11)),
    ({'norm': 'log'}, (1, 11)),
    ({'norm': Normalize(vmax=20)}, (0, 20))])
def test_surface_limits_left_open_span_the_clip(kwargs, limits, df):
    # the first frame is all zeros: limits from it alone show one colour
    values = np.arange(N_FRAMES)[:, None, None] * np.ones((N_FRAMES, 8, 12))
    layer, = run(Pitch(), df, [AnimationSurface(values, (0, 120, 0, 80),
                                                **kwargs)])
    assert layer.im.get_clim() == limits


@pytest.mark.parametrize('as_callable', [False, True])
def test_surface_does_not_draw_masked_cells(as_callable, df):
    values = np.ma.masked_less(np.tile(np.arange(12.), (N_FRAMES, 8, 1)), 3)
    layer, = run(Pitch(), df, [AnimationSurface(
        (lambda frames, i: values[i]) if as_callable else values,
        extent=(0, 120, 0, 80))])
    assert np.array_equal(np.ma.getmaskarray(layer.im.get_array()),
                          values.mask[-1])


@pytest.mark.parametrize('line_zorder, zorder, blit', [
    (0.9, 0.7, False), (0.9, 1, True), (2, 1, False)])
def test_blitting_is_off_under_the_pitch_lines(line_zorder, zorder, blit, df):
    # it would paint the surface over the lines that belong on top
    surface = AnimationSurface(np.zeros((N_FRAMES, 8, 12)),
                               extent=(0, 120, 0, 80), zorder=zorder)
    fig, anim = animate(Pitch(line_zorder=line_zorder), df, frame='frame',
                        ids='player',
                        layers=[surface, AnimationScatter(ids=IDS, zorder=3)])
    assert surface.im.get_zorder() == zorder
    assert anim._blit is blit


def _legend(ax):
    ax.scatter([], [], label='Home')
    ax.legend(loc='center')


def _text(ax, zorder=3):
    ax.text(40, 30, 'GOAL', fontsize=60, zorder=zorder)


def _play(fig, anim, n_frames=3):
    """Play frames as in a window, and return what it shows."""
    fig.canvas.draw()                          # the first time it starts
    for _ in range(n_frames):
        anim._step()
    return np.array(fig.canvas.buffer_rgba())


@pytest.mark.parametrize('add, pitch_kws, blitted', [
    (_legend, {}, False),
    (_text, {}, False),
    (lambda ax: ax.inset_axes([0.2, 0.2, 0.4, 0.4]), {}, False),
    (lambda ax: ax.figure.text(0.3, 0.6, 'DRAFT', fontsize=60), {}, False),
    (None, {'positional': True, 'positional_zorder': 3}, False),
    # nothing of these is drawn over the players, so it stays fast
    (None, {}, True),
    (None, {'axis': True, 'label': True, 'tick': True}, True),
    (lambda ax: ax.set_title('Title'), {}, True),
    (lambda ax: _text(ax, zorder=0.95), {}, True)],
    ids=['legend', 'text', 'inset', 'figure text', 'positional lines',
         'nothing', 'axis', 'title', 'text below'])
def test_live_playback_keeps_what_is_on_top_there(add, pitch_kws, blitted,
                                                  df):
    layer = AnimationScatter(ids=IDS, s=3000)
    fig, anim = animate(Pitch(**pitch_kws), df, frame='frame', ids='player',
                        layers=[layer])
    if add is not None:
        add(fig.axes[0])                       # after animate has returned
    shown = _play(fig, anim)
    assert layer.collection.get_animated() is blitted
    if not blitted:
        fig.canvas.draw()                      # everything, in its order
        assert np.array_equal(shown, fig.canvas.buffer_rgba())


def test_a_legend_can_be_added_while_it_plays(df):
    fig, anim = animate(Pitch(), df, frame='frame', ids='player',
                        layers=[AnimationScatter(ids=IDS, s=3000)])
    without_players = _play(fig, anim, n_frames=0)
    _play(fig, anim)
    _legend(fig.axes[0])
    shown = _play(fig, anim)
    fig.canvas.draw()
    assert np.array_equal(shown, fig.canvas.buffer_rgba())
    assert (shown != without_players).any(axis=-1).mean() > 0.05


@pytest.mark.parametrize('blit', [True, False])
def test_blit_can_be_set(blit, df):
    layer = AnimationScatter(ids=IDS)
    fig, anim = animate(Pitch(), df, frame='frame', ids='player',
                        layers=[layer], blit=blit)
    _legend(fig.axes[0])
    _play(fig, anim)
    assert layer.collection.get_animated() is blit


@pytest.mark.parametrize('tight_layout', [True, False])
def test_a_title_does_not_move_the_pitch_in_a_saved_clip(tight_layout, df,
                                                         tmp_path):
    # the tight layout goes halfway each time that a frame is rendered
    fig, anim = animate(Pitch(), df, frame='frame', ids='player',
                        layers=[AnimationScatter(ids=IDS)],
                        draw_kws={'tight_layout': tight_layout})
    ax = fig.axes[0]
    ax.set_title('Title', fontsize=20)
    tops = []
    anim.save(tmp_path / 'clip.gif', writer='mplsoccer_gif',
              progress_callback=lambda i, n: tops.append(ax.bbox.y1))
    assert len(tops) == N_FRAMES and np.ptp(tops) < 0.1      # pixels


@pytest.mark.parametrize('as_callable', [False, True])
def test_none_draws_nothing_in_that_frame(as_callable, df):
    def first_frame_only(value):
        if as_callable:
            return lambda frames, i: value if i == 0 else None
        return {0: value, 1: None}
    shape = [np.array([[20, 10], [80, 10], [80, 70]])]
    layers = [AnimationPolygon(first_frame_only(shape)),
              AnimationLines(segments=first_frame_only(shape)),
              AnimationLines(groups=first_frame_only([['p0', 'p1']]))]
    for frame, n_drawn in ((0, 1), (1, 0)):
        for layer in run(Pitch(), df, layers, frames=[frame]):
            assert len(layer.collection.get_paths()) == n_drawn


@pytest.mark.parametrize('layer, match', [
    (AnimationPolygon(np.zeros((3, 2))), 'wrap a single array in a list'),
    (AnimationLines(segments=np.zeros((3, 2))), 'wrap a single array'),
    (AnimationLines(groups=IDS), 'wrap its ids in a second list'),
    (AnimationLines(groups={0: IDS}), 'wrap its ids in a second list'),
    (AnimationLines(groups=[['p0', 'p9']]), "'p9' is not an entity id"),
    (AnimationFollow([50, 51], width=40), 'target has 2 values'),
    (AnimationScoreboard(['0:00', '0:01']), 'texts has 2 entries')])
def test_input_of_the_wrong_shape_raises(layer, match, df):
    with pytest.raises(ValueError, match=match):
        run(Pitch(), df, [layer])


@pytest.mark.parametrize('layer', [
    AnimationPolygon([np.zeros((3, 2))] * N_FRAMES),
    AnimationLines(segments=[np.zeros((2, 2))] * N_FRAMES),
    AnimationLines(groups=[['p0', 'p1']] * N_FRAMES)],
    ids=['polys', 'segments', 'groups'])
def test_a_list_with_one_entry_per_frame_warns(layer, df):
    # they are all drawn in every frame; one per frame takes a dict
    with pytest.warns(UserWarning, match='pass a dict'):
        run(Pitch(), df, [layer])


def test_follow_turns_blitting_off(df):
    fig, anim = animate(Pitch(), df, frame='frame', ids='player',
                        layers=[AnimationScatter(ids=IDS)])
    assert anim._blit
    fig, anim = animate(Pitch(), df, frame='frame', ids='player',
                        layers=[AnimationScatter(ids=IDS),
                                AnimationFollow(target=np.full(N_FRAMES, 50.),
                                                width=40)])
    assert not anim._blit


@pytest.mark.parametrize('form', [
    np.array, lambda target: dict(enumerate(target)),
    lambda target: lambda frames, i: target[i]])
def test_follow_without_a_target_waits_or_stays(form, df):
    target = [None, np.nan, 40, 42, None] + [50] * (N_FRAMES - 5)
    fig, anim = animate(Pitch(), df, frame='frame', ids='player',
                        layers=[AnimationFollow(form(target), width=20)])
    # it waits at 40 and stays at 42; the last frame 0 is a replay
    for frame, centre in ((0, 40), (2, 40), (4, 42), (11, 50), (0, 40)):
        anim._draw_frame(frame)
        assert fig.axes[0].get_xlim() == (centre - 10, centre + 10)


def test_follow_keeps_a_flipped_direction_of_play(df):
    fig, ax = Pitch().draw()
    ax.invert_xaxis()
    animate(Pitch(), df, frame='frame', ids='player', ax=ax,
            layers=[AnimationFollow([50] * N_FRAMES, width=20)])
    assert ax.get_xlim() == (60, 40)


def test_scoreboard_default_sits_inside_the_axes(df):
    layer, = run(Pitch(), df, [AnimationScoreboard(texts='clock')])
    ax = layer.text.axes
    assert ax.bbox.contains(*layer.text.get_window_extent().p0)
    assert ax.bbox.contains(*layer.text.get_window_extent().p1)


@pytest.mark.parametrize('kwargs', [
    {'ha': 'right', 'va': 'bottom'},
    {'horizontalalignment': 'right', 'verticalalignment': 'bottom'}])
def test_text_alignment_takes_either_spelling(kwargs, df):
    board, names = run(Pitch(), df, [AnimationScoreboard('clock', **kwargs),
                                     AnimationText(ids=IDS, **kwargs)])
    for text in (board.text, *names.texts):
        assert (text.get_ha(), text.get_va()) == ('right', 'bottom')


def test_gif_writer_is_registered_and_composites_alpha():
    assert writers['mplsoccer_gif'] is GifWriter
    assert not GifWriter()._supports_transparency()


def test_gif_writer_shares_one_palette_and_takes_the_animation_fps(df, tmp_path):
    from PIL import Image
    # large markers that change colour on grass: a palette per frame would
    # put well over 256 colours in the file
    fig, anim = animate(Pitch(pitch_color='grass', stripe=True), df,
                        frame='frame', ids='player', fps=20,
                        layers=[AnimationScatter(ids=IDS, hue='speed', s=2000)])
    anim.save(tmp_path / 'clip.gif', writer='mplsoccer_gif', dpi=40)
    colours = set()
    with Image.open(tmp_path / 'clip.gif') as im:
        assert im.n_frames == N_FRAMES
        assert im.info['duration'] == 50          # 1000 / fps
        assert im.info['loop'] == 0               # for ever
        for k in range(im.n_frames):
            im.seek(k)
            colours |= {colour for _, colour
                        in im.convert('RGB').getcolors(maxcolors=1 << 24)}
    assert len(colours) <= 256


@pytest.mark.parametrize('fps, n_shown', [(25, 12), (30, 12), (60, 8)])
def test_gif_plays_at_the_speed_of_the_animation(fps, n_shown, df, tmp_path):
    from PIL import Image
    fig, anim = animate(Pitch(), df, frame='frame', ids='player', fps=fps,
                        layers=[AnimationScatter(ids=IDS)])
    anim.save(tmp_path / 'clip.gif', writer='mplsoccer_gif', dpi=40)
    durations = []
    with Image.open(tmp_path / 'clip.gif') as im:
        for k in range(im.n_frames):
            im.seek(k)
            durations.append(im.info['duration'])
    assert len(durations) == n_shown
    assert sum(durations) == pytest.approx(1000 * N_FRAMES / fps, abs=5)
    assert min(durations) >= 20               # browsers slow down the others


@pytest.mark.parametrize('color', ['white', '#22312b'])
def test_gif_keeps_the_colour_of_the_pitch(color, df, tmp_path):
    from PIL import Image
    fig, anim = animate(Pitch(pitch_color=color, line_color='grey'), df,
                        frame='frame', ids='player',
                        layers=[AnimationScatter(ids=IDS, hue='speed')])
    fig.set_facecolor(color)
    anim.save(tmp_path / 'clip.gif', writer='mplsoccer_gif', dpi=40)
    with Image.open(tmp_path / 'clip.gif') as im:
        corner = im.convert('RGB').getpixel((0, 0))
    assert corner == tuple(round(255 * value) for value in to_rgb(color))


def test_row_order_mode_requires_frame_sorted_rows(df):
    sorted_by_frame = df.sort_values(['frame', 'player'])
    block = Frames.from_columns(sorted_by_frame, 'frame', 'x', 'y')
    expected = Frames.from_columns(df, 'frame', 'x', 'y', ids='player')
    assert np.allclose(block.xy, expected.xy, equal_nan=True)
    with pytest.raises(ValueError, match='sorted by frame'):
        Frames.from_columns(df.sort_values(['player', 'frame']), 'frame',
                            'x', 'y')
    with pytest.raises(ValueError, match='Pass ids='):
        Frames.from_columns(sorted_by_frame[1:], 'frame', 'x', 'y')


def test_duplicate_frame_entity_rows_raise(df):
    with pytest.raises(ValueError, match=r"frame=\['period', 'frame'\]"):
        Frames.from_columns(pd.concat([df, df]), 'frame', 'x', 'y',
                            ids='player')


def test_composite_frame_key_and_single_column_list(df):
    halves = pd.concat([df.assign(period=1), df.assign(period=2)])
    block = Frames.from_columns(halves, ['period', 'frame'], 'x', 'y',
                                ids='player')
    assert block.n_frames == 2 * N_FRAMES
    assert block.frame_index[0] == (1, 0) and block.frame_index[-1] == (2, 11)
    block = Frames.from_columns(df, ['frame'], 'x', 'y', ids='player')
    assert block.frame_index[0] == 0          # scalar keys, not 1-tuples


@pytest.mark.parametrize('frame', ['frame', ['period', 'frame']])
def test_missing_frame_keys_raise(frame, df):
    data = df.assign(period=1, frame=df.frame.where(df.frame != 3))
    with pytest.raises(ValueError, match='missing values'):
        Frames.from_columns(data, frame, 'x', 'y', ids='player')


@pytest.mark.parametrize('start', [pd.Timestamp('2026-01-01'), pd.Timedelta(0)])
def test_dicts_are_looked_up_by_time_keys(start, df):
    data = df.assign(frame=start + pd.to_timedelta(df.frame, unit='s'))
    texts = df.frame.astype(str)
    layers = run(Pitch(), data, [
        AnimationScoreboard(dict(zip(data.frame, texts))),
        AnimationScoreboard(dict(zip(data.frame.to_numpy(), texts)))])
    assert [layer.text.get_text() for layer in layers] == ['11', '11']
    # from numpy 2.2 its time scalars are found too, so check the type
    block = Frames.from_columns(data, 'frame', 'x', 'y', ids='player')
    assert isinstance(block.frame_index[0], type(start))


def test_polars_times_keep_their_time_zone(df):
    pl = pytest.importorskip('polars')
    start = pd.Timestamp('2026-01-01', tz='UTC')
    data = pl.DataFrame({
        'time': [start + pd.Timedelta(f, 's') for f in df.frame],
        **{name: df[name].to_list() for name in ('player', 'x', 'y')}})
    board = AnimationScoreboard(dict(zip(data['time'], df.frame.astype(str))))
    fig, anim = animate(Pitch(), data, frame='time', ids='player',
                        layers=[board])
    anim._draw_frame(11)
    assert board.text.get_text() == '11'


@pytest.mark.parametrize('make_layer', [
    AnimationScoreboard, AnimationPolygon,
    lambda spec: AnimationLines(groups=spec),
    lambda spec: AnimationLines(segments=spec),
    lambda spec: AnimationFollow(spec, width=40)],
    ids=['texts', 'polys', 'groups', 'segments', 'target'])
def test_dicts_with_another_kind_of_key_raise(make_layer, df):
    # they would draw nothing in any frame, without a word
    for key, kind in (('5', 'str'), ((1, 5), 'tuple')):
        with pytest.raises(ValueError, match=f'the dict keys .* .{kind}.'):
            run(Pitch(), df, [make_layer({key: []})])
    run(Pitch(), df, [make_layer({99: []})])   # a goal in another clip


def test_nullable_columns_have_gaps_too(df):
    data = df.convert_dtypes()
    assert data.x.dtype == 'Int64' and data.x.isna().any()
    block, expected = (Frames.from_columns(columns, 'frame', 'x', 'y',
                                           ids='player')
                       for columns in (data, df))
    np.testing.assert_array_equal(block.xy, expected.xy)
    assert block.frame_index.tolist() == list(range(N_FRAMES))


@pytest.mark.parametrize('ids, dtype', [
    (IDS, 'str'), ([101, 102, 103, 104], 'float'),
    ([101, 102, 103, 104], 'Int64')])
def test_rows_without_an_id_raise(ids, dtype, df):
    # they would be drawn as the last entity
    data = df.assign(player=df.player.map(dict(zip(IDS, ids))).astype(dtype))
    data.loc[data.player == ids[1], 'player'] = np.nan
    with pytest.raises(ValueError, match=f'{N_FRAMES} rows have no id') as err:
        Frames.from_columns(data, 'frame', 'x', 'y', ids='player')
    # the advice in the message has to work for each kind of column
    advice = re.search(r"data\[.*?\.fillna\('ball'\)", str(err.value)).group()
    data['player'] = eval(advice)
    block = Frames.from_columns(data, 'frame', 'x', 'y', ids='player')
    # NFL ids are numbers, so a layer has to take a mixture as well
    assert block.select([ids[2], 'ball']).tolist() == [
        list(block.entity_index).index(ids[2]),
        list(block.entity_index).index('ball')]


def test_layer_ids_give_the_order_of_drawing_and_styling(df):
    block = Frames.from_columns(df, 'frame', 'x', 'y', ids='player')
    assert block.select(None).tolist() == [0, 1, 2, 3]
    assert block.select('p2').tolist() == [2]
    # one that is not in the data keeps its place, and so do the colours in a
    # list; a dataframe column repeats the ids, but each is drawn once
    assert block.select(['p2', 'bench', 'p0', 'p2']).tolist() == [2, -1, 0]
    # the order of a set would change from run to run
    assert block.select({'p2', 'bench', 'p0'}).tolist() == [0, 2]


def test_ids_matching_no_entity_raise(df):
    with pytest.raises(ValueError, match='matched 0 of'):
        run(Pitch(), df, [AnimationScatter(ids=[0, 1])])
    with pytest.raises(ValueError, match='ids are empty'):
        run(Pitch(), df, [AnimationScatter(ids=[])])


def test_animate_onto_existing_axes_per_layer(df):
    pitch = Pitch()
    fig, axs = pitch.draw(ncols=2)
    fig_, anim = animate(pitch, df, frame='frame', ids='player', ax=axs[0],
                         layers=[AnimationTrail(ids=IDS[:2], hue='speed'),
                                 AnimationScatter(ids=IDS[2:], hue='speed',
                                                  ax=axs[1])])
    assert fig_ is fig
    trail, scatter = anim._func(3)          # one animation drives both
    assert trail.axes is axs[0] and scatter.axes is axs[1]
    # the figure keeps its layout engine; the animated artists stay out
    assert type(fig.get_layout_engine()).__name__ != 'PlaceHolderLayoutEngine'
    assert not trail.get_in_layout() and not scatter.get_in_layout()


def test_animate_in_a_subfigure(df, tmp_path):
    fig = plt.figure()
    ax = fig.subfigures(1, 2)[0].subplots()
    pitch = Pitch()
    pitch.draw(ax=ax)
    whole, anim = animate(pitch, df, frame='frame', ids='player', ax=ax,
                          layers=[AnimationScatter(ids=IDS)])
    assert whole is fig                        # a part cannot be saved
    anim.save(tmp_path / 'clip.gif', writer='mplsoccer_gif', dpi=40)


def test_ax_rejects_draw_kws_and_multi_pitch_draw_kws(df):
    pitch = Pitch()
    fig, ax = pitch.draw()
    with pytest.raises(ValueError, match='draw_kws'):
        animate(pitch, df, frame='frame', ids='player', ax=ax,
                layers=[], draw_kws={'figsize': (3, 3)})
    with pytest.raises(ValueError, match='pass ax='):
        animate(pitch, df, frame='frame', ids='player', layers=[],
                draw_kws={'ncols': 2})
