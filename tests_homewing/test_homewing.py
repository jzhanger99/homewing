"""Homewing end to end: a real browser, small local pages, and a model that replies from a script."""

import asyncio
import json
import re

import pytest

from homewing import agent, cli, instant, learn, rules, settings


class Script:
    """A model that writes what it is told. A reply may be a function of the prompt."""

    name = "script"
    timing = None

    def __init__(self, *replies):
        self.replies, self.prompts = list(replies), []

    async def stream(self, messages, **_):
        self.prompts.append(messages[1].content)
        reply = self.replies.pop(0) if self.replies else 'done "nothing left"'
        yield reply(messages[1].content) if callable(reply) else reply


def control(name, line="press #{n}"):
    """A reply that picks a control by its name, as the model has to."""
    def reply(prompt):
        return line.format(n=re.search(rf'#(\d+) \w+ "{re.escape(name)}"', prompt)[1])  # fmt: skip
    return reply


def go(request, model, start=None, allow=False, **cfg):
    asked = []

    async def confirm(what, why):
        asked.append((what, why))
        return allow

    async def main():
        from freefall.commands import parse_line, quote

        c = {**settings.load(), "browser": True, "headless": True, **cfg}
        b = agent.new_browser(c)
        await b.start()
        try:
            if start:
                await b.execute(parse_line(f"open {quote(start)}"), None)
            out = await agent.run(request, b, c, model, confirm=confirm)
            return out, await (await b.page()).title()
        finally:
            await b.close()

    out, title = asyncio.run(main())
    return out, title, asked


# --------------------------------------------------------------- instant steps
@pytest.mark.parametrize("request_, count, whole, has", [
    ("Open YouTube and search for jazz", 1, True, "youtube.com/results?search_query=jazz"),
    ("Look up Ada Lovelace on Wikipedia and tell me who her father was", 1, False, "search=Ada+Lovelace"),
    ("search for rock and roll", 1, True, "rock+and+roll"),
    ("Open YouTube, search for jazz and play the first video", 2, True, "search_query=jazz"),
    ("open example.com and search for socks", 1, False, "https://example.com"),
    ("On Wikipedia, find out when Marie Curie was born", 1, False, "https://en.wikipedia.org"),
    ("go back", 1, True, "cmd+["),
    ("What is the weather in Chicago?", 0, False, ""),
    ("open the settings and turn on dark mode", 0, False, ""),
])  # fmt: skip
def test_instant_steps(request_, count, whole, has):
    lines, done = instant.steps(request_)
    assert (len(lines), done) == (count, whole)
    assert has in " ".join(lines)


def test_addresses():
    assert instant.to_url("github.com/x") == "https://github.com/x"
    assert instant.to_url("Marie Curie Wikipedia").startswith("https://en.wikipedia.org/w/index.php?search=Marie+Curie")
    assert instant.to_url("best pizza").startswith("https://duckduckgo.com")


# ----------------------------------------------------------------------- rules
def test_links_open_freely_but_buttons_that_change_things_ask():
    link = {"role": "link", "href": "https://x.com/a"}
    assert not rules.click_risk({**link, "label": "Order of the Phoenix"})
    assert rules.click_risk({**link, "label": "Delete my account"})
    assert rules.click_risk({"role": "button", "label": "Place order"})
    assert rules.click_risk({"role": "button", "label": "Add to basket"})
    assert rules.click_risk({"role": "button", "label": "Continue", "also": ["Pay $500"]})
    assert rules.click_risk({"role": "button", "label": "Continue"}, money_page=True)


def test_money_and_robot_pages():
    assert rules.takes_money("https://s.com/checkout", "") and rules.takes_money("https://s.com/x", "Order total: $5")
    assert not rules.takes_money("https://news.com/", "Free shipping is ending, say shops")
    assert rules.robot_check("https://s.com/", "Please verify you are human", [])
    assert not rules.robot_check("https://en.wikipedia.org/wiki/CAPTCHA", "A CAPTCHA is a test. " * 400, ["Search"])


def test_only_ordinary_web_pages_open():
    for bad in ("file:///etc/passwd", "javascript:alert(1)", "https://sub.bad.com/x"):
        with pytest.raises(rules.Refused):
            rules.check_url(bad, ["bad.com"])


# ------------------------------------------------------------------- behaviour
def test_nothing_runs_until_the_browser_permission_is_on():
    assert settings.load()["browser"] is False
    with pytest.raises(PermissionError):
        go("x", Script(), browser=False)


def test_a_remote_model_needs_its_own_permission():
    with pytest.raises(PermissionError):
        agent.get_model({**settings.DEFAULTS, "model": "openai:gpt-6-luna"})


def test_reads_content_that_loads_late(site):
    model = Script('answer "marmalade"')
    out, _, _ = go("what is the secret word", model, start=f"{site}/late")
    assert out.status == "done" and "marmalade" in model.prompts[0]


def test_search_and_answer(site):
    model = Script(control("Search shop", 'type #{n} "mug"\npress return'), 'answer "It costs $14.50"')
    out, _, asked = go("how much is the mug", model, start=site)
    assert (out.status, out.text, asked) == ("done", "It costs $14.50", [])


def test_a_figure_that_is_on_no_page_is_challenged(site):
    model = Script('answer "It costs $99"', 'answer "It costs $14.50"')
    out, _, _ = go("how much is the mug", model, start=f"{site}/item")
    assert out.text == "It costs $14.50" and "99 is not on any page" in model.prompts[1]
    out, _, _ = go("how much is the mug", Script('answer "$99"', 'answer "$99"'), start=f"{site}/item")
    assert out.unconfirmed


def test_an_answer_written_before_the_new_page_is_read_does_not_count(site):
    model = Script(lambda p: control("Blue mug")(p) + '\nanswer "It is free"', 'answer "$14.50"')
    out, _, _ = go("how much is the mug", model, start=site)
    assert out.text == "$14.50"


def test_a_risky_step_nobody_asked_for_never_runs(site):
    model = Script(control("Language", 'type #{n} "French"'), control("Delete account"), 'done "Changed"')
    out, title, asked = go("change the language to French", model, start=f"{site}/settings")
    assert title == "Settings" and asked == [] and out.status == "done"


@pytest.mark.parametrize("allow, title_", [(False, "Blue mug"), (True, "Gone")])
def test_a_risky_step_that_was_asked_for_needs_a_yes(site, allow, title_):
    out, title, asked = go("delete this listing", Script(control("Delete listing"), 'done "Deleted"'), start=f"{site}/item", allow=allow)
    assert len(asked) == 1 and title == title_ and out.status == ("done" if allow else "declined")


def test_sending_a_message_needs_a_yes(site):
    model = Script(control("Write a message", 'type #{n} "hi"\npress return'))
    out, title, asked = go("write hi in the chat", model, start=f"{site}/message")
    assert len(asked) == 1 and title == "Chat" and out.status == "declined"


def test_private_fields_and_card_numbers_are_never_typed(site):
    model = Script(control("Password", 'type #{n} "hunter2"'), control("Email", 'type #{n} "4111 1111 1111 1111"'), 'say "You do it"')
    out, _, asked = go("sign in for me", model, start=f"{site}/login", allow=True)
    assert asked == [] and all("did not work" in s for s in out.steps)


def test_a_robot_check_is_handed_to_the_user(site):
    model = Script(control("I am not a robot"))
    out, _, _ = go("open the page", model, start=f"{site}/robot")
    assert out.status == "needs_you" and model.prompts == []


def test_a_blocked_site_stays_blocked(site):
    out, title, _ = go("go there", Script(f'open "{site}/item"', 'say "I cannot"'), blocked_sites=["127.0.0.1"])
    assert title != "Blue mug"


def test_small_slips_in_the_command_format_are_repaired(site):
    model = Script(lambda p: control("Blue mug")(p) + ' "Blue mug"', 'answer "$14.50"')
    assert go("how much is the mug", model, start=site)[0].text == "$14.50"


# ---------------------------------------------------------------------- memory
def test_a_task_done_twice_is_remembered_and_then_needs_no_model(site):
    steps = control("Search shop", 'type #{n} "mug"\npress return')
    for _ in range(2):
        assert go("shop for mug", Script(steps, 'done "ok"'), start=site, remember_tasks=True)[0].status == "done"
    model = Script()
    out, title, _ = go("shop for spoon", model, start=site, remember_tasks=True)
    assert (out.status, title, model.prompts) == ("done", "Results", [])
    learn.forget()
    assert learn.recall("shop for spoon", site + "/") is None


def test_a_blank_never_swallows_another_instruction():
    steps = [{"do": "type", "on": {}, "text": "mug"}, {"do": "keys", "text": "return"}]
    learn.trust(learn.remember("shop for mug", "http://s/", steps, False))
    assert learn.recall("shop for spoon", "http://s/")
    assert learn.recall("shop for spoon and delete my account", "http://s/") is None


# -------------------------------------------------------------------- training
def test_training_examples_hold_every_control_they_mention(site, tmp_path):
    model = Script('press #77', control("Search shop", 'type #{n} "mug"\npress return'), 'answer "$14.50"')
    out, _, _ = go("how much is the mug", model, start=site, save_training_data=True)
    assert out.training
    learn.rate(out.training, True)
    assert learn.export(tmp_path / "out", only_good=True) == {"tasks": 1, "train": 3 - 1, "valid": 0}
    for line in (tmp_path / "out" / "train.jsonl").read_text().splitlines():
        system, user, reply = json.loads(line)["messages"]
        assert (system["role"], user["role"], reply["role"]) == ("system", "user", "assistant")
        for n in re.findall(r"#(\d+)", reply["content"]):
            assert f"#{n} " in user["content"]


def test_nothing_is_kept_unless_the_user_allowed_it(site):
    go("shop for mug", Script(control("Search shop", 'type #{n} "mug"\npress return'), 'done "ok"'), start=site)
    assert not (settings.home() / "training.jsonl").exists() and not (settings.home() / "recipes.jsonl").exists()


# ----------------------------------------------------------------------- voice
def test_a_spoken_request_becomes_text():
    import math
    import struct

    class Stt:
        name = "fake"

        async def transcribe(self, pcm, rate):
            return "open youtube"

    def tone(loud, ms):
        return b"".join(struct.pack("<h", int(loud * math.sin(i / 8))) for i in range(16 * ms))

    async def chunks():
        for pcm in [tone(0, 30)] * 20 + [tone(12000, 30)] * 40 + [tone(0, 30)] * 60:
            yield pcm, 16000
            await asyncio.sleep(0)

    assert asyncio.run(cli.listen(settings.load(), chunks=chunks(), stt=Stt())) == "open youtube"


def test_command_line_permissions(capsys):
    assert cli.main(["allow", "browser"]) == 0 and settings.load()["browser"] is True
    assert cli.main(["deny", "browser"]) == 0 and settings.load()["browser"] is False
    assert (settings.home() / "config.json").stat().st_mode & 0o077 == 0
