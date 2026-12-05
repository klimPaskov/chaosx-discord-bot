from chaosx_bot.bot import PUBLIC_ASK_REDIRECT, public_ask_rejection_reason


IN_DOMAIN = [
    "how do I set up the AI agentic modding workflow for hoi4?",
    "which comfyui workflow should I use for portraits?",
    "what is the hoi4 agent tools mcp?",
    "how do I install the mod and become a tester?",
    "where can I watch your tutorials?",
    "do you have a donation page?",
]


def test_modding_tooling_questions_are_in_domain():
    for question in IN_DOMAIN:
        assert public_ask_rejection_reason(question) is None, question


def test_general_chat_is_still_refused():
    for question in ("give me a pasta recipe", "write me a poem", "capital of france?"):
        assert public_ask_rejection_reason(question) == PUBLIC_ASK_REDIRECT


def test_redirect_wording_is_modding_and_workflow_first():
    assert "modding" in PUBLIC_ASK_REDIRECT
    assert "workflows" in PUBLIC_ASK_REDIRECT
    assert "official links" not in PUBLIC_ASK_REDIRECT  # the old, outdated wording


def test_scope_refusal_of_a_game_or_workflow_question_is_wrong():
    from chaosx_bot.bot import is_scope_redirect, looks_in_scope, scope_refusal_is_wrong

    old = "I can only answer Chaos Redux and modding questions. Try asking about events, scenarios, mechanics."
    assert is_scope_redirect(old) and is_scope_redirect(PUBLIC_ASK_REDIRECT)
    assert not is_scope_redirect("Not until Paradox rewrites Clausewitz, so don't hold your breath.")
    # Hoops 2026-12-05: "Hoi4 on rust when?" is obviously a server question.
    assert looks_in_scope("Hoi4 on rust when?")
    assert scope_refusal_is_wrong(old, "Hoi4 on rust when?")
    assert scope_refusal_is_wrong(PUBLIC_ASK_REDIRECT, "if I get banned from Claude, what should I pick?")
    assert scope_refusal_is_wrong(PUBLIC_ASK_REDIRECT, "when?", channel_name="vibe-coding-general")
    assert scope_refusal_is_wrong(PUBLIC_ASK_REDIRECT, "anything new?", help_center=True)
    # Genuinely unrelated or blocked requests keep their refusal.
    assert not scope_refusal_is_wrong(PUBLIC_ASK_REDIRECT, "what is the capital of france")
    assert not scope_refusal_is_wrong(PUBLIC_ASK_REDIRECT, "give me a cake recipe for hoi4 night")
    assert not scope_refusal_is_wrong(PUBLIC_ASK_REDIRECT, "write a python script that scrapes discord")
    assert not scope_refusal_is_wrong("Clausewitz is C++.", "Hoi4 on rust when?")


def test_public_prompt_scope_is_modding_first_and_answers_banter():
    from chaosx_bot.hermes_bridge import PUBLIC_ASK_BOUNDARY

    assert "When in doubt, answer." in PUBLIC_ASK_BOUNDARY
    assert "Claude Code, Codex" in PUBLIC_ASK_BOUNDARY and "Hearts of Iron IV itself" in PUBLIC_ASK_BOUNDARY
    assert PUBLIC_ASK_REDIRECT in PUBLIC_ASK_BOUNDARY
    assert "official links." not in PUBLIC_ASK_BOUNDARY.split("When in doubt")[0][-400:]
