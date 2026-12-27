""" Test the StatsBomb parsing without the network."""

import pandas as pd

from mplsoccer.soccer.statsbomb import _match_dataframe, flatten_event


def _match(match_id, match_date, kick_off):
    return {'match_id': match_id, 'match_date': match_date, 'kick_off': kick_off,
            'last_updated': '2020-07-29T05:00:00.000'}


def test_match_dataframe_all_null_kick_off():
    """ Some seasons have a null kick_off for every match (e.g. the 2004/05 Champions League).
    The whole column is then object dtype and pandas 3 refused to add it to the str match_date.
    The kick_off should parse to NaT rather than raising (#128)."""
    df = _match_dataframe([_match(1, '2005-05-25', None), _match(2, '2005-05-26', None)])
    assert df['kick_off'].isna().all()
    assert pd.api.types.is_datetime64_any_dtype(df['kick_off'])
    assert df['match_date'].tolist() == [pd.Timestamp('2005-05-25'), pd.Timestamp('2005-05-26')]


def test_match_dataframe_mixed_kick_off():
    """ A missing kick_off stays missing and a present one keeps its time, in either row order."""
    for rows in ([_match(1, '2005-05-25', '19:45:00.000'), _match(2, '2005-05-26', None)],
                 [_match(2, '2005-05-26', None), _match(1, '2005-05-25', '19:45:00.000')]):
        df = _match_dataframe(rows).set_index('match_id')
        assert df.loc[1, 'kick_off'] == pd.Timestamp('2005-05-25 19:45:00')
        assert pd.isna(df.loc[2, 'kick_off'])


def test_match_dataframe_kick_off():
    """ Kick-offs combine the match date and time."""
    df = _match_dataframe([_match(1, '2005-05-25', '19:45:00.000'),
                           _match(2, '2005-05-26', '20:00:00.000')])
    assert df['kick_off'].tolist() == [pd.Timestamp('2005-05-25 19:45:00'),
                                       pd.Timestamp('2005-05-26 20:00:00')]


def test_events_without_formation():
    """ A match excerpt can contain passes without a Starting XI or Tactical Shift. """
    rows = [{'id': 'pass', 'index': 1, 'period': 2, 'timestamp': '00:01:02.000',
             'type': {'id': 30, 'name': 'Pass'}, 'location': [60, 40],
             'pass': {'end_location': [75, 30]}}]
    events, _, _, tactics = flatten_event(rows, match_id=1)
    assert events.loc[0, 'type_name'] == 'Pass'
    assert events.loc[0, 'end_x'] == 75
    assert tactics.empty


def test_events_with_formation():
    """ Retain formation strings and missing values when tactics are present. """
    rows = [{'id': 'lineup', 'index': 1, 'period': 1, 'timestamp': '00:00:00.000',
             'type': {'id': 35, 'name': 'Starting XI'}, 'tactics': {'formation': 433}},
            {'id': 'pass', 'index': 2, 'period': 1, 'timestamp': '00:00:01.000',
             'type': {'id': 30, 'name': 'Pass'}}]
    events, _, _, _ = flatten_event(rows, match_id=1)
    assert events.loc[0, 'tactics_formation'] == '433'
    assert pd.isna(events.loc[1, 'tactics_formation'])
