from datetime import datetime, timedelta, timezone

import garageclose

T0 = datetime(2026, 10, 20, 17, 0, tzinfo=timezone.utc)


def at(s):
    return T0 + timedelta(seconds=s)


def run(d, steps):
    """steps: (seconds, door, status, at_home); the events, as (second, kind, info)."""
    return [(s, k, i) for s, door, status, home in steps for k, i in d.step(door, status, home, at(s))]


def play(steps, sights=(), people=0):
    """The pure part end to end, with the camera and its loop stood in for. steps: (second, door,
    status, locked, speed) at the tick; sights: seconds at which a vehicle goes out of the garage in
    front of the camera, seen only if a watch is running then. Returns (events, the Departure)."""
    d, events, end, pending = garageclose.Departure(), [], None, sorted(sights)
    for s, door, status, locked, speed in steps:
        now = at(s)
        while pending and pending[0] <= s:
            t = pending.pop(0)
            if d.watching and (end is None or t <= end):
                d.sighted(at(t), people)
                d.watching, end = False, None
        if d.watching and end is not None and now >= at(end):  # the watch timed out: the loop asks again, or stops
            more = d.wanted(now)
            end = end + more if more else None
            d.watching = bool(more)
        for k, i in d.step(door, status, True, now, locked=locked, speed=speed):
            events.append((s, k, i))
            if k == "watch":
                end = s + i["seconds"]
    return events, d


def kinds(events):
    return [(s, k) for s, k, _ in events]


def test_the_door_opening_starts_the_camera_for_ten_minutes_and_the_close_logs_the_timings():
    # 10-19 16:55 as it happened: Ready +112 s, camera +205 s, Driving +248 s, the door closed by hand +218 s
    d = garageclose.Departure()
    ev = run(d, [(0, "closed", "Sleeping", True), (5, "open", "Sleeping", True)])
    assert ev == [(5, "watch", {"seconds": garageclose.DOOR_WATCH_S})] and garageclose.DOOR_WATCH_S == 600.0
    ev = run(d, [(117, "open", "Ready", True), (200, "open", "Ready", True)])
    assert ev == []  # one watch at a time; the wake extended it
    d.watching, d.seen, d.did = False, at(210), "would close"
    ev = run(d, [(223, "closed", "Ready", True), (253, "closed", "Driving", False)])
    assert [(s, k) for s, k, _ in ev] == [(223, "departure")]
    t = ev[0][2]
    assert t["opened"] == at(5) and (t["wake_s"], t["ignition_s"], t["seen_s"], t["closed_s"], t["did"]) == (112, 112, 205, 218, "would close")
    assert t["unlock_s"] is None and t["driving_s"] is None


def test_a_door_left_open_rearms_on_the_car_waking_for_a_while_not_for_ever():
    d = garageclose.Departure()
    run(d, [(0, "closed", "Sleeping", True), (5, "open", "Sleeping", True)])
    d.watching = False  # that watch saw nothing
    assert run(d, [(1000, "open", "Sleeping", True), (3000, "open", "Sleeping", True)]) == []  # past the door's window: quiet
    assert run(d, [(3010, "open", "Ready", True)]) == [(3010, "watch", {"seconds": garageclose.SIGNAL_WATCH_S["wake"]})]
    d.watching = False
    assert run(d, [(3300, "open", "Ready", True)]) == [(3300, "watch", {"seconds": garageclose.READY_WATCH_S})]  # still on: kept going
    d.watching = False
    assert run(d, [(3010 + 1790, "open", "Ready", True)]) == [(4800, "watch", {"seconds": garageclose.READY_WATCH_S})]
    d.watching = False
    assert run(d, [(3010 + 1800 + 130, "open", "Ready", True)]) == []  # on half an hour: run out
    d.watching = False
    assert run(d, [(5000, "open", "Idle", True), (5100, "open", "Ready", True)])[-1][1] == "watch"  # off and on again: a new half hour


def test_a_door_open_when_first_read_arms_on_the_car_waking_not_before():
    d = garageclose.Departure()
    assert run(d, [(0, "open", "Sleeping", True), (60, "open", "Sleeping", True)]) == []
    assert [k for _, k, _ in run(d, [(70, "open", "Driving", True)])] == ["watch"]


def test_the_door_opening_while_the_car_is_away_is_someone_else():
    d = garageclose.Departure()
    assert run(d, [(0, "closed", "Driving", False), (5, "open", "Driving", False)]) == []


def test_ha_unread_changes_nothing_and_a_close_with_no_opening_seen_logs_nothing():
    d = garageclose.Departure()
    assert run(d, [(0, "closed", "Sleeping", True), (5, None, "Sleeping", True)]) == []
    assert d.door == "closed"
    d = garageclose.Departure()
    assert run(d, [(0, "open", "Sleeping", True), (5, "closed", "Sleeping", True)]) == []


def test_the_car_woken_just_before_the_door_counts_for_this_departure():
    d = garageclose.Departure()
    run(d, [(0, "closed", "Sleeping", True), (10, "closed", "Ready", True), (40, "open", "Ready", True)])
    d.watching = False
    ev = run(d, [(300, "closed", "Driving", True)])
    assert ev[0][1] == "departure" and ev[0][2]["wake_s"] == -30


def test_a_door_opened_for_the_car_driving_in_watches_but_is_no_departure_until_it_shows_life_again():
    # A real departure: the door opened for the car coming home, stood open 212 s, closed by hand
    d = garageclose.Departure()
    got = run(d, [(-60, "closed", "Driving", False), (0, "closed", "Driving", True), (5, "open", "Driving", True), (30, "open", "Idle", True), (217, "closed", "Idle", True)])
    assert [(s, k) for s, k, _ in got] == [(5, "watch"), (217, "stop")]  # the camera watched; nothing went, nothing logged
    d.watching = False
    run(d, [(240, "closed", "Driving", False), (300, "open", "Driving", True), (320, "open", "Idle", True)])  # home again, the door left open
    d.watching = False  # its ten minutes ran out
    assert [(s, k) for s, k, _ in run(d, [(2000, "open", "Ready", True)])] == [(2000, "watch")]  # later it wakes to go
    d.watching = False
    assert [k for _, k, _ in run(d, [(2300, "closed", "Driving", False)])] == ["departure"]


def test_a_car_in_gear_in_the_garage_when_the_door_opens_is_leaving():
    d = garageclose.Departure()
    assert run(d, [(0, "closed", "Driving", True), (5, "open", "Driving", True)]) == [(5, "watch", {"seconds": garageclose.DOOR_WATCH_S})]


def test_the_owner_getting_out_of_the_car_that_just_came_in_arms_nothing():
    d = garageclose.Departure()
    steps = [(-60, "closed", "Driving", False), (0, "closed", "Driving", True), (5, "open", "Driving", True), (30, "open", "Idle", True)]
    run(d, steps)
    d.step("open", "Idle", True, at(60), locked=True)
    assert d.step("open", "Idle", True, at(70), locked=False) == []  # unlocked a minute after it came in
    assert d.step("open", "Idle", True, at(80), locked=True) == []


def test_the_doors_unlocking_or_opening_arms_a_long_watch_and_each_new_sign_extends_it():
    d = garageclose.Departure()
    run(d, [(0, "closed", "Sleeping", True), (5, "open", "Sleeping", True)])
    d.watching = False
    d.step("open", "Sleeping", True, at(1000), locked=True, doors_open=False)
    ev = d.step("open", "Sleeping", True, at(1010), locked=False, doors_open=False)  # unlocked
    assert ev == [("watch", {"seconds": garageclose.MAX_WATCH_S})] and d.until == at(1010 + 720)
    d.step("open", "Sleeping", True, at(1100), locked=False, doors_open=False)
    d.step("open", "Sleeping", True, at(1300), locked=False, doors_open=True)  # a door opened: extends
    assert d.until == at(1300 + 720)
    assert d.signals["unlock"] == at(1010) and d.signals["doors"] == at(1300)


# ---- the camera and the car must agree


def test_a_pull_out_with_no_word_from_the_car_waits_for_its_moving_report():
    """The car's Driving report trails the camera by a poll: with no sign before, the close waits for it."""
    d = garageclose.Departure()
    run(d, [(0, "closed", "Sleeping", True), (5, "open", "Sleeping", True)])  # no word from the car yet
    d.sighted(at(100))
    assert d.step("open", "Sleeping", True, at(103), speed=0) == []
    ev = d.step("open", "Driving", True, at(150), speed=8)
    assert [k for k, _ in ev] == ["close"] and ev[0][1]["people"] == 0 and ev[0][1]["car"] is True


def test_another_car_pulling_out_leaves_the_door_open_and_the_camera_watching():
    d = garageclose.Departure()
    run(d, [(0, "closed", "Sleeping", True), (5, "open", "Sleeping", True)])
    d.watching = False
    d.sighted(at(50))
    assert d.step("open", "Sleeping", True, at(55), speed=0) == []
    ev = d.step("open", "Sleeping", True, at(50 + 121), speed=0)
    assert [k for k, _ in ev] == ["other", "watch"] and ev[0][1]["theirs"] is False and d.other == at(50) and d.seen is None


def test_another_car_reporting_moving_makes_the_pull_out_theirs_even_with_ours_unlocked():
    d = garageclose.Departure()
    d.step("closed", "Idle", True, at(0), locked=True)
    d.step("open", "Idle", True, at(5), locked=False)  # unlocked: ours could be going
    d.watching = False
    d.sighted(at(50))
    ev = d.step("open", "Idle", True, at(53), locked=False, others_moving=True)
    assert [k for k, _ in ev][:1] == ["other"] and ev[0][1]["theirs"] is True


def test_a_fresh_sign_of_life_closes_on_the_sighting_without_waiting_for_the_slower_report():
    """The car woke and went Ready a minute before the camera saw a vehicle go: that is the car
    going, and its Driving report, a poll behind, is not waited for."""
    d = garageclose.Departure()
    run(d, [(0, "closed", "Sleeping", True), (5, "open", "Sleeping", True), (40, "open", "Ready", True)])
    d.sighted(at(100))
    ev = d.step("open", "Ready", True, at(103), speed=0)
    assert [k for k, _ in ev] == ["close"] and ev[0][1]["moved"] is None


def test_the_car_that_showed_life_is_named_as_the_one_that_went():
    d = garageclose.Departure()
    run(d, [(0, "closed", "Sleeping", True), (5, "open", "Sleeping", True), (40, "open", "Ready", True)])
    d.sighted(at(100))
    ev = d.step("open", "Ready", True, at(103), speed=0)
    assert [k for k, _ in ev] == ["close"] and ev[0][1]["car"] is True


def test_the_door_closing_by_hand_before_the_car_confirms_is_a_departure_with_no_close():
    d = garageclose.Departure()
    run(d, [(0, "closed", "Ready", True), (5, "open", "Ready", True)])
    d.sighted(at(100))
    d.watching = False
    ev = d.step("closed", "Ready", True, at(110))
    assert [k for k, _ in ev] == ["departure"] and ev[0][1]["did"] == "door closed before the car confirmed" and ev[0][1]["seen_s"] == 95


def test_the_door_closing_ends_a_running_watch():
    d = garageclose.Departure()
    run(d, [(0, "closed", "Sleeping", True)])
    d.step("open", "Sleeping", True, at(5))
    assert d.watching
    assert [k for k, _ in d.step("closed", "Sleeping", True, at(60))] == ["departure", "stop"]


# ---- replays of real days. Times are seconds from the door opening (T0), the car is Alpha.


def test_replay_2026_10_22_morning_both_pull_outs_close_as_they_happen():
    # 08:47:18 door opens (+0) and a Tesla pulls out at 08:48 (+45): under this rule the door closes
    # behind it at once. The Lucid, asleep, is said not to be the car that went.
    Z, Y = "Sleeping", "Driving"
    steps = [(-5, "closed", Z, True, 0), (0, "open", Z, True, 0)] + [(s, "open", Z, True, 0) for s in range(10, 120, 10)]
    ev, _ = play(steps, sights=[45])
    assert "close" not in [k for _, k in kinds(ev)], "the Tesla is not the Lucid: the door stays open"
    # 09:26: the door opened again for the Lucid (asleep); the camera sees it out at +12 s and the door
    # closes on its first report, Driving, 28 s later.
    later = [(-5, "closed", Z, True, 0), (0, "open", Z, True, 0), (5, "open", Z, True, 0), (10, "open", Z, True, 0), (15, "open", Z, True, 0), (40, "open", Y, True, 23 / 1.609)]
    ev2, _ = play(later, sights=[12])
    assert [(s, k) for s, k, _ in ev2 if k == "close"] == [(40, "close")]


def test_replay_2026_10_21_the_three_closes_still_close():
    # The camera saw the car out 146, 170 and 191 s after the door opened; the Lucid (here as on 10-19:
    # Ready about +112 s, Driving reported 43 s after the camera) confirms inside the window.
    for seen in (146, 170, 191):
        steps = [(-5, "closed", "Sleeping", True, 0), (0, "open", "Sleeping", True, 0)]
        steps += [(s, "open", "Ready" if s >= 112 else "Sleeping", True, 0) for s in range(10, seen + 40, 10)]
        steps += [(s, "open", "Driving", True, 14) for s in range(seen + 40, seen + 60, 5)]
        ev, _ = play(sorted(steps, key=lambda x: x[0]), sights=[seen])
        closes = [s for s, k in kinds(ev) if k == "close"]
        assert len(closes) == 1 and 0 <= closes[0] - seen <= 60, (seen, kinds(ev))
    # and with no sign from the car but the door, the 210 s door watch still reaches the slowest of them
    steps = (
        [(-5, "closed", "Idle", True, 0), (0, "open", "Idle", True, 0)] + [(s, "open", "Idle", True, 0) for s in range(10, 230, 10)] + [(s, "open", "Driving", True, 14) for s in range(235, 250, 5)]
    )
    ev, _ = play(sorted(steps, key=lambda x: x[0]), sights=[191])
    assert [k for _, k in kinds(ev)].count("close") == 1


def test_another_car_leaving_while_ours_stays_parked_leaves_the_door_open():
    steps = [(-5, "closed", "Sleeping", True, 0), (0, "open", "Sleeping", True, 0)] + [(s, "open", "Sleeping", True, 0) for s in range(10, 400, 10)]
    ev, d = play(steps, sights=[45])
    assert "close" not in [k for _, k in kinds(ev)] and d.other == at(45)


def test_replay_2026_11_25_the_model_y_backs_out_then_the_lucid_leaves_and_only_the_lucid_closes_it():
    # 11:09:37 the door opens, the Lucid having woken 55 s before (a phone nearby); the Model Y parked in
    # the drive backs out at +94 s. The Lucid unlocks and goes Ready at +729 s and leaves about +1220 s.
    steps = [(-60, "closed", "Sleeping", True, 0), (-55, "closed", "Idle", True, 0), (0, "open", "Idle", True, 0)]
    steps += [(s, "open", "Idle", True, 0) for s in range(10, 729, 10)]
    steps += [(729, "open", "Ready", False, 0)] + [(s, "open", "Ready", False, 0) for s in range(740, 1220, 10)]
    steps += [(s, "open", "Driving", False, 5) for s in range(1220, 1260, 5)]
    ev, d = play(steps, sights=[94, 1215])
    got = kinds(ev)
    assert [k for s, k in got if s < 729].count("other") == 1, got
    assert [s for s, k in got if k == "close"] == [1220], "closed behind the Lucid, not the Model Y"


def test_replay_2026_11_23_dropped_off_and_backed_straight_out_closes():
    # Home 13:50, the door opened for the car, a passenger out in the garage, in Park and straight back out:
    # the Lucid said Driving at every poll, so only the camera knew it went
    steps = [(-60, "closed", "Driving", None, 34.4), (0, "open", "Driving", None, 6.3), (47, "open", "Driving", None, 2.3), (94, "open", "Driving", None, 6.6), (110, "open", "Driving", None, 23.1)]
    events, d = play(steps, sights=[100])
    assert kinds(events)[:1] == [(0, "watch")] and (110, "close") in kinds(events)


def test_the_car_on_in_park_while_loading_keeps_the_camera_until_it_pulls_out():
    # 12-11 13:50: woken and unlocked 5 s before the door, Ready at +116 s, on in Park until it backed
    # out about +770 s; the camera's last window ran out at +600 s and nothing watched the car go
    steps = [(-60, "closed", "Sleeping", True, 0), (-5, "closed", "Idle", False, 0), (0, "open", "Idle", False, 0)]
    steps += [(s, "open", "Ready", False, 0) for s in range(116, 790, 5)]  # the tick runs every few seconds; the car reads Ready throughout
    steps += [(820, "open", "Driving", True, 5), (850, "closed", "Driving", True, 20)]
    events, _ = play(steps, sights=[770])  # backed out between polls; the car's Driving came after
    assert "close" in [k for _, k in kinds(events)], kinds(events)


def test_a_sign_from_just_before_the_door_keeps_its_own_window():
    d = garageclose.Departure()
    run(d, [(0, "closed", "Sleeping", True)])
    d.step("closed", "Idle", True, at(10), locked=True)
    d.step("closed", "Idle", True, at(20), locked=False)  # unlocked 20 s before the door
    d.step("open", "Idle", True, at(40), locked=False)
    assert d.until == at(20 + garageclose.SIGNAL_WATCH_S["unlock"])


def test_replay_2026_12_19_woken_and_seen_as_its_kind_closes_at_the_sighting():
    # 17:15: the Lucid woke, showed nothing else, and was seen going out at +142 s; its Driving came at
    # +162 s and the owner closed the door by hand at +167 s. Seen as a Lucid Gravity, it closes at once.
    d = garageclose.Departure()
    run(d, [(0, "closed", "Sleeping", True), (5, "open", "Sleeping", True), (60, "open", "Idle", True)])
    d.sighted(at(142), kind=0.97)
    ev = d.step("open", "Idle", True, at(144), speed=0)
    assert [k for k, _ in ev] == ["close"] and ev[0][1]["by"] == "kind"
    ev = run(d, [(167, "closed", "Driving", True)])
    assert ev[0][1] == "departure" and ev[0][2]["like"] == 0.97


def test_a_car_not_its_kind_waits_for_the_cars_own_word_as_before():
    # 11-25: the Model Y backing out scored 0.04; the Lucid had only woken
    d = garageclose.Departure()
    run(d, [(0, "closed", "Sleeping", True), (5, "open", "Sleeping", True), (60, "open", "Idle", True)])
    d.sighted(at(94), kind=0.04)
    assert d.step("open", "Idle", True, at(96), speed=0) == []
    ev = d.step("open", "Idle", True, at(94 + 121), speed=0)
    assert [k for k, _ in ev][:1] == ["other"]


def test_replay_2026_12_22_seen_as_its_kind_while_it_reads_offline_closes():
    # 16:54: door open, the Lucid seen going at +51 s (0.988) while it still read offline (Driving came at +71 s);
    # the owner closed the door by hand at +76 s. The sight is enough.
    d = garageclose.Departure()
    run(d, [(0, "closed", "Sleeping", True), (5, "open", "Sleeping", True)])
    d.sighted(at(51), kind=0.988)
    ev = d.step("open", "Sleeping", True, at(52), speed=0)
    assert [k for k, _ in ev] == ["close"] and ev[0][1]["by"] == "kind" and d.signals == {}


def test_below_the_cut_with_no_sign_of_life_waits():
    d = garageclose.Departure()
    run(d, [(0, "closed", "Sleeping", True), (5, "open", "Sleeping", True)])
    d.sighted(at(50), kind=0.89)
    assert d.step("open", "Sleeping", True, at(52), speed=0) == []


def test_its_kind_does_not_overrule_another_car_reporting_moving():
    d = garageclose.Departure()
    run(d, [(0, "closed", "Sleeping", True), (5, "open", "Sleeping", True), (60, "open", "Idle", True)])
    d.sighted(at(90), kind=0.95)
    assert d.step("open", "Idle", True, at(92), speed=0, others_moving=True) == [], "kept for this car's own word"
    ev = d.step("open", "Idle", True, at(90 + 121), speed=0)
    assert [k for k, _ in ev][:1] == ["other"] and ev[0][1]["theirs"] is True


def test_replay_2026_12_23_seen_as_its_kind_while_another_car_moves_closes_on_its_own_report():
    # 10:45: seen going at +653 s (0.999) while another car of the house was moving; the Lucid's Driving came 21 s
    # later, after the sighting had been given to the other car, and the owner closed the door by hand.
    d = garageclose.Departure()
    run(d, [(0, "closed", "Sleeping", True), (5, "open", "Sleeping", True), (76, "open", "Idle", True)])
    d.sighted(at(658), kind=0.999)
    assert d.step("open", "Idle", True, at(659), speed=0, others_moving=True) == []
    ev = d.step("open", "Driving", True, at(679), speed=5, others_moving=True)
    assert [k for k, _ in ev][:1] == ["close"] and ev[0][1]["by"] == "moved"


def test_replay_2026_12_24_unlocked_and_staying_while_another_car_leaves_keeps_the_door_open():
    # 08:41: the Lucid woke at +51 s and was unlocked at +61 s; another car pulled out at +102 s, 0.002 like it.
    # The unlock closed the door behind the other car, and the Lucid never moved.
    d = garageclose.Departure()
    d.step("closed", "Sleeping", True, at(0), locked=True)
    d.step("open", "Sleeping", True, at(5), locked=True)
    d.step("open", "Idle", True, at(56), locked=True)
    d.step("open", "Idle", True, at(66), locked=False)
    assert "unlock" in d.signals
    d.sighted(at(107), kind=0.002)
    d.watching = False  # the sighting ended the watch
    assert d.step("open", "Idle", True, at(108), speed=0, locked=False) == []
    ev = d.step("open", "Idle", True, at(107 + 121), speed=0, locked=False)
    assert [k for k, _ in ev] == ["other", "watch"], "the camera goes on watching for the Lucid"


def test_its_own_moving_report_closes_whatever_the_camera_made_of_it():
    d = garageclose.Departure()
    run(d, [(0, "closed", "Sleeping", True), (5, "open", "Sleeping", True), (60, "open", "Ready", True)])
    d.sighted(at(100), kind=0.02)
    assert d.step("open", "Ready", True, at(102), speed=0) == []
    ev = d.step("open", "Driving", True, at(130), speed=8)
    assert [k for k, _ in ev][:1] == ["close"] and ev[0][1]["by"] == "moved"


def test_the_old_reasons_say_which_closed_it():
    d = garageclose.Departure()
    run(d, [(0, "closed", "Sleeping", True), (5, "open", "Sleeping", True), (40, "open", "Ready", True)])
    d.sighted(at(100), kind=None)
    assert d.step("open", "Ready", True, at(103), speed=0)[0][1]["by"] == "going"
