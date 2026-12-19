from wifipicker.idle import notification_reason


def test_fullscreen_and_presentation_states_are_busy():
    assert notification_reason(2) == "fullscreen app"
    assert notification_reason(3) == "fullscreen game"
    assert notification_reason(4) == "presentation mode"


def test_store_app_and_other_states_are_not_busy():
    # 7 is QUNS_APP: a Store app is running, not necessarily fullscreen.
    for state in (1, 5, 6, 7, 99):
        assert notification_reason(state) is None
