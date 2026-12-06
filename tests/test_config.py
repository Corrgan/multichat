

def test_highlight_words_are_cleaned():
    from multichat.core.config import clean_words

    assert clean_words([" clip ", "", "Clip", 3, "bug", "x" * 99]) == ["clip", "bug", "x" * 40]
    assert len(clean_words([f"w{i}" for i in range(50)])) == 30
