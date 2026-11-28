from trustroom.assistant import about


def test_story_in_the_language_asked():
    assert about.about_reply("Can you tell me the story of you, Barry?", "en").startswith("I'm Barry")
    assert about.about_reply("Wer bist du?", "fr").startswith("Ich bin Barry")
    assert about.about_reply("chi sei?", "en").startswith("Sono Barry")


def test_money_questions_are_not_small_talk():
    assert about.about_reply("Barry, how much did I spend on restaurants in October?", "en") is None
    assert about.about_reply("Wer bist du und wie viel habe ich gespart?", "de") is None
