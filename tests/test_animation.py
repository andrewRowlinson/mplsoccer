"""Tests for mplsoccer.animation: ingestion, the layers' per-frame
updates, channel-mapped styling and animating onto an existing axes."""
import io

import numpy as np
import pandas as pd
import pytest
from matplotlib.animation import writers
from matplotlib.colors import Normalize
import matplotlib.pyplot as plt

from mplsoccer import (Pitch, VerticalPitch, animate, AnimationScatter,
                       AnimationTrail, AnimationArrows, AnimationSurface,
                       AnimationText, AnimationFollow, AnimationScoreboard,
                       AnimationLines, AnimationPolygon, GifWriter,
                       halfcircle_marker)
from mplsoccer.animation import Frames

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
    from mplsoccer import arrowhead_marker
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


def test_rotation_nan_hides_marker_and_label(df):
    data = df.copy()
    data.loc[(data.player == 'p1') & (data.frame == 11), 'o'] = np.nan
    layer, = run(Pitch(), df if False else data,
                 [AnimationScatter(ids=IDS, rotation='o', label=True)])
    paths = layer.collection.get_paths()
    assert len(paths[2].vertices) == 0 and len(paths[3].vertices) == 0
    assert len(paths[0].vertices) > 0


def test_empty_label_draws_nothing(df):
    # entities missing from a label mapping (the ball) get no label
    layers = run(Pitch(), df, [AnimationScatter(ids=IDS, label=True),
                               AnimationText(ids=IDS, vectorized=True)],
                 label={'p0': 7})
    glyphs = layers[0].collection.get_paths()[1::2]
    assert len(glyphs[0].vertices) > 0
    assert all(len(g.vertices) == 0 for g in glyphs[1:])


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


def test_trail_restarts_at_each_play(df):
    plays = pd.concat([df.assign(play=1), df.assign(play=2)])
    trail = AnimationTrail(ids=['p0'], length=4)
    fig, anim = animate(Pitch(), plays, frame=['play', 'frame'], ids='player',
                        layers=[trail])
    anim._draw_frame(N_FRAMES + 1)            # play 2, second frame
    drawn = [segment.tolist() for segment in trail.collection.get_segments()
             if len(segment) == 2]
    assert drawn == [[[20, 10], [23, 11]]]    # nothing from play 1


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
    fig, anim = animate(Pitch(line_zorder=line_zorder), df, frame='frame',
                        ids='player', layers=[
                            AnimationSurface(np.zeros((N_FRAMES, 8, 12)),
                                             extent=(0, 120, 0, 80),
                                             zorder=zorder),
                            AnimationScatter(ids=IDS, zorder=3)])
    assert anim._blit is blit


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
        for k in range(im.n_frames):
            im.seek(k)
            colours |= {colour for _, colour
                        in im.convert('RGB').getcolors(maxcolors=1 << 24)}
    assert len(colours) <= 256


def test_row_order_mode_requires_frame_sorted_rows(df):
    sorted_by_frame = df.sort_values(['frame', 'player'])
    block = Frames.from_columns(sorted_by_frame, 'frame', 'x', 'y')
    expected = Frames.from_columns(df, 'frame', 'x', 'y', ids='player')
    assert np.allclose(block.xy, expected.xy, equal_nan=True)
    with pytest.raises(ValueError, match='sorted by frame'):
        Frames.from_columns(df.sort_values(['player', 'frame']), 'frame',
                            'x', 'y')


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


@pytest.mark.parametrize('ids', [IDS, [101., 102., 103., 104.]])
def test_rows_without_an_id_raise(ids, df):
    # they would be drawn as the last entity
    data = df.assign(player=df.player.map(dict(zip(IDS, ids))))
    data.loc[data.player == ids[1], 'player'] = np.nan
    with pytest.raises(ValueError, match=f'{N_FRAMES} rows have no id'):
        Frames.from_columns(data, 'frame', 'x', 'y', ids='player')


def test_layer_ids_can_mix_numbers_and_strings(df):
    # NFL ids are numbers and the football has none until it is filled in
    nfl_ids = df.player.map({'p0': 101., 'p1': 102., 'p2': 103.}).fillna('ball')
    block = Frames.from_columns(df.assign(player=nfl_ids), 'frame', 'x', 'y',
                                ids='player')
    assert block.select([101, 'ball']).tolist() == [True, False, False, True]
    assert block.select('ball').tolist() == [False, False, False, True]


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


def test_ax_rejects_draw_kws_and_multi_pitch_draw_kws(df):
    pitch = Pitch()
    fig, ax = pitch.draw()
    with pytest.raises(ValueError, match='draw_kws'):
        animate(pitch, df, frame='frame', ids='player', ax=ax,
                layers=[], draw_kws={'figsize': (3, 3)})
    with pytest.raises(ValueError, match='pass ax='):
        animate(pitch, df, frame='frame', ids='player', layers=[],
                draw_kws={'ncols': 2})
