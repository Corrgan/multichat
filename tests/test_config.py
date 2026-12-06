

def test_highlight_words_are_cleaned():
    from multichat.core.config import clean_words

    assert clean_words([" clip ", "", "Clip", 3, "bug", "x" * 99]) == ["clip", "bug", "x" * 40]
    assert len(clean_words([f"w{i}" for i in range(50)])) == 30


def test_overlay_link_has_only_changed_options():
    from multichat.ui.dialogs import overlay_link

    assert overlay_link(8765) == "http://127.0.0.1:8765/?fade=0&size=20"
    url = overlay_link(8765, fade=30, max_lines=10, size=28, platforms=["kick", "twitch"], badges=False,
                       alerts=False, group=2)
    assert url == ("http://127.0.0.1:8765/?fade=30&size=28&max=10&platforms=twitch,kick"
                   "&badges=0&alerts=0&group=2")
