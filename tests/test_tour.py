from glance.config import GeneralCfg
from glance.ui import tour


def test_steps_name_this_users_shortcuts():
    hk = dict(GeneralCfg().hotkeys)
    steps = tour.steps(hk)
    assert [s.title for s in steps] == ["While you type", "Select any text", "Tell Glance",
                                        "Glance Shot", "Make it yours"]
    tell = next(s for s in steps if s.title == "Tell Glance")
    assert tell.keys and tell.keys[-1].casefold() == "t"
    hk["tell"] = ""
    assert next(s for s in tour.steps(hk) if s.title == "Tell Glance").keys == ()
    from glance.ui.look import GLYPHS

    assert all(s.glyph in GLYPHS for s in steps)


def test_the_wayland_notification_names_the_tell_key():
    title, body = tour.notification({"tell": "Super+Alt+t"})
    assert title == "Welcome to Glance" and "Super+Alt+T" in body.replace("+t", "+T")
    assert tour.notification({})[1].endswith("tones.")


def test_the_stamp_shows_the_tour_once(tmp_path):
    stamp = tour.TourStamp(tmp_path / "state" / "tour-shown")
    assert not stamp.seen()
    stamp.mark()
    assert stamp.seen() and tour.TourStamp(tmp_path / "state" / "tour-shown").seen()
    tour.TourStamp(tmp_path / "missing-file-as-dir" / "x").mark()  # creates its directory
