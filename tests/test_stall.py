import sys

from glance.daemon import stall


def test_a_stall_is_logged_once_with_where_then_how_long(capsys):
    t = [0.0]
    here = sys._getframe()
    import threading

    w = stall.StallWatch(lambda ms, fn: None, now=lambda: t[0],
                         frames=lambda: {threading.get_ident(): here})
    w.check()
    assert "main_loop_stall" not in capsys.readouterr().err
    t[0] = 2.5  # the main loop has not beaten for 2.5 s (over STALL_S)
    w.check()
    w.check()  # one line per stall
    err = capsys.readouterr().err
    assert err.count("main_loop_stall ") == 1 and "at0=outside_glance" in err  # glance frames only
    t[0] = 3.0
    w._heartbeat()  # the loop is back: it was blocked from 0 to 3 s
    w.check()
    assert "main_loop_stall_over ms=3000" in capsys.readouterr().err


def test_where_names_glance_frames_only():
    def fake(module, line, name, back=None):
        code = type("C", (), {"co_name": name})()
        return type("F", (), {"f_code": code, "f_lineno": line, "f_back": back,
                              "f_globals": {"__name__": module}})()

    # a checkout under a folder named glance (CI) is no Glance code: the module decides
    f = fake("glance.features.selection_actions", 12, "on_input",
             fake("gi.overrides", 3, "x", fake("glance.daemon.main", 99, "main",
                                               fake("test_stall", 5, "test"))))
    assert stall.where(f) == ["features.selection_actions:12:on_input",
                              "daemon.main:99:main"]


def test_where_makes_every_location_a_safe_log_token():
    def fake(name):
        code = type("C", (), {"co_name": name})()
        return type("F", (), {"f_code": code, "f_lineno": 7, "f_back": None,
                              "f_globals": {"__name__": "glance.daemon.main"}})()

    assert stall.where(fake("<lambda>")) == ["daemon.main:7:_lambda_"]
