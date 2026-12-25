"""
============
Vision cones
============

An arc showing where each player is looking is just a rotating marker:
a wedge ``Path`` with its point on the player, turned to where the head
points. That takes body-pose data. If you only have positions, turn the
players the way they run, as in the orientation example.

The clip is Messi's solo goal against Getafe in 2007. It is an estimate
made with AI from TV footage, not measured tracking data
(`how it was made
<https://github.com/andrewRowlinson/soccerviewer-assets/tree/main/messi-getafe-2007>`_).
"""
from urllib.request import urlretrieve

from fastforward import skillcorner
from matplotlib.path import Path
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from mplsoccer import Pitch, animate, AnimationScatter

ASSETS = ('https://raw.githubusercontent.com/andrewRowlinson/'
          'mplsoccer-assets/main/animation/')
pose_path = urlretrieve(ASSETS + 'messi_getafe_pose.jsonl.gz')[0]
# Keep every frame and the coordinates of the file. By default
# fast-forward drops the frames when nobody has the ball, and turns the
# pitch so that the home team attacks to the right.
with open(pose_path, 'rb') as pose_file:
    ds = skillcorner.load_tracking(
        raw_data=pose_file,
        meta_data=urlretrieve(ASSETS + 'messi_getafe_match.json')[0],
        only_alive=False, orientation='static_away_home')
df = ds.tracking.to_pandas()
players = ds.players.to_pandas()
home_id = ds.teams['team_id'][0]
home = players.loc[players.team_id == home_id, 'player_id'].tolist()
away = players.loc[players.team_id != home_id, 'player_id'].tolist()

##############################################################################
# fast-forward keeps the tracking table lean, so read the points of the
# body straight from the raw file. The head points from between the ears
# to the nose.
pitch = Pitch(pitch_type='skillcorner', pitch_length=105, pitch_width=68,
              goal_type='line')
raw = pd.read_json(pose_path, lines=True, compression='gzip')
pose = pd.json_normalize(raw.to_dict('records'), 'player_data', 'frame')
nose, left_ear, right_ear = (np.stack(pose[f'joints.{point}.xyz'])
                             for point in ('nose', 'lEar', 'rEar'))
ears = (left_ear + right_ear) / 2
looking, _ = pitch.calculate_angle_and_distance(ears[:, 0], ears[:, 1],
                                                nose[:, 0], nose[:, 1],
                                                degrees=True)
looking = pd.DataFrame({'frame_id': pose['frame'].astype(int),
                        'player_id': pose['player_id'].astype(str),
                        'looking': looking})
df = df.merge(looking, how='left', on=['frame_id', 'player_id'])

##############################################################################
# The cone is a sixty-degree wedge of the unit circle with its point at
# the origin, authored facing up like all rotation markers. Barcelona are
# drawn last, so the defenders do not hide Messi.
cone = Path.wedge(60, 120)

fig, anim = animate(pitch, df, frame='frame_id', x='x', y='y',
                    ids='player_id',
                    layers=[AnimationScatter(ids=away, rotation='looking',
                                             marker=cone, s=4800,
                                             color='#2c7bb6', alpha=0.25,
                                             lw=0, zorder=1),
                            AnimationScatter(ids=home, rotation='looking',
                                             marker=cone, s=4800,
                                             color='#d7191c', alpha=0.25,
                                             lw=0, zorder=1),
                            AnimationScatter(ids=away, s=100,
                                             color='#2c7bb6', ec='black',
                                             zorder=2),
                            AnimationScatter(ids=home, s=100,
                                             color='#d7191c', ec='black',
                                             zorder=2),
                            AnimationScatter(ids=['ball'], s=30,
                                             color='yellow', ec='black',
                                             zorder=3)])
plt.show()

##############################################################################
# In a Jupyter notebook, set the animation display once and end a cell
# with the animation object to get an interactive player, or save the
# clip to a file. Both are commented out so the gallery does not run them.

# plt.rcParams['animation.html'] = 'jshtml'
# anim
# anim.save('animation.gif', writer='mplsoccer_gif', dpi=80)
