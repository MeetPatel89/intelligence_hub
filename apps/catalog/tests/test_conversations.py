"""Follow-up questions: conversations kept on the server, and how much of one an agent is shown again."""
import json
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
import pytest

from catalog_api.app import app
from catalog_api.settings import Settings
from ihub_core import ChatResponse, Message
from ihub_core.testing import FakeChatModel
from ihub_semantic import ai, assistant, config, conversation, conversation_store, progress, run_store, seed, store
from ihub_semantic.budgets import HistoryBudget
from ihub_semantic.conversation import Unit
from ihub_semantic.conversation_store import SqlConversationStore, Turn, current
from ihub_semantic.planner import CONTINUES, READ_ALONE, plan_question
from ihub_semantic.storage.tables import conversations

DEV = {"name": "j.doe", "role": "developer"}
DOMAIN = "producer_licensing"
STATUS = {"kind": "dataset", "id": "licenses", "sub": "fields/status"}
PLAN = {"type": "rows", "dataset": "licenses", "filters": [{"field": "termination_date", "op": "gte", "values": ["2025-09-01"]}]}


def tokens(text):
    return (len(text) + 3) // 4


def reply(body):
    return ChatResponse(Message.from_text("assistant", json.dumps(body) if isinstance(body, dict) else body))


def asked(store_, key, question, plan=PLAN, *, author="j.doe", session="c1", domain=DOMAIN, outcome="ok", rows=3):
    place = store_.begin(author, "answering", session, key, question=question, domain=domain)
    store_.finish(author, "answering", session, key, place.attempt, status="ok", plan=plan, outcome=outcome, row_count=rows)
    return place


def thread(*questions, total=None):
    turns = [Turn(n, str(n), "ok", question, plan=PLAN, outcome="ok", row_count=3) for n, question in enumerate(questions, 1)]
    return conversation.Thread("answering", "j.doe", "c1", "next", earlier=turns, total=total or len(turns))


# ---------------------------------------------------------------- the store

def test_turns_keep_the_order_they_were_asked_in_and_a_retry_keeps_its_place():
    kept = current()
    first = asked(kept, "1", "Licenses terminated since September")
    second = kept.begin("j.doe", "answering", "c1", "2", question="now only Ohio", domain=DOMAIN)
    assert (first.seq, second.seq) == (1, 2)
    # Asking the first turn again after the second keeps its place and, until it finishes, its answer.
    again = kept.begin("j.doe", "answering", "c1", "1", question="Licenses terminated since September", domain=DOMAIN)
    assert (again.seq, again.attempt) == (1, 2)
    earlier, total = kept.earlier("j.doe", "answering", "c1", "2", limit=5)
    assert total == 1 and earlier[0].plan == PLAN and earlier[0].row_count == 3
    # The attempt that was overtaken does not overwrite; the newest one does.
    assert not kept.finish("j.doe", "answering", "c1", "1", first.attempt, status="ok", plan={"type": "rows", "dataset": "stale"})
    assert kept.finish("j.doe", "answering", "c1", "1", again.attempt, status="ok", plan=PLAN, outcome="ok", row_count=9)
    assert kept.earlier("j.doe", "answering", "c1", "2", limit=5)[0][0].row_count == 9
    # A turn reads only what was asked before it.
    assert kept.earlier("j.doe", "answering", "c1", "1", limit=5) == ([], 0)


def test_a_turn_keeps_whether_its_plan_continued_the_conversation():
    kept = current()
    mine = ("j.doe", "answering", "c1", "1")
    assert kept.get(*mine) is None
    first = kept.begin(*mine, question="now by status", domain=DOMAIN)
    kept.finish(*mine, first.attempt, status="ok", plan=PLAN, continued=True)
    assert kept.get(*mine).continued and kept.get(*mine).plan == PLAN
    # An attempt that says nothing of it (a typed query run again) leaves it. One that planned again decides it.
    again = kept.begin(*mine, question="now by status", domain=DOMAIN)
    kept.finish(*mine, again.attempt, status="ok", plan=PLAN)
    assert kept.get(*mine).continued
    third = kept.begin(*mine, question="now by status", domain=DOMAIN)
    kept.finish(*mine, third.attempt, status="ok", plan=PLAN, continued=False)
    assert not kept.get(*mine).continued
    kept.finish(*mine, third.attempt, status="ok", plan=PLAN, continued=True)
    kept.begin("j.doe", "answering", "c1", "2", question="and by state", domain=DOMAIN)
    assert [turn.continued for turn in kept.earlier("j.doe", "answering", "c1", "2", limit=5)[0]] == [True]
    # A turn is read by the person and the agent it belongs to.
    assert kept.get("m.chen", "answering", "c1", "1") is None and kept.get("j.doe", "assistant", "c1", "1") is None
    assert kept.get("j.doe", "answering", "c1", "9") is None


def test_a_conversation_belongs_to_one_person_and_one_agent():
    kept = current()
    asked(kept, "1", "Licenses terminated since September")
    assert kept.earlier("m.chen", "answering", "c1", limit=5) == ([], 0)
    assert kept.earlier("j.doe", "assistant", "c1", limit=5) == ([], 0)
    # The same id from someone else is another conversation, not a refusal that would say this one exists.
    assert asked(kept, "1", "How many producers", author="m.chen").seq == 1
    assert [t.question for t in kept.earlier("j.doe", "answering", "c1", limit=5)[0]] == ["Licenses terminated since September"]


def test_concurrent_questions_get_different_places():
    kept = current()
    kept.begin("j.doe", "answering", "c1", "0", question="first", domain=DOMAIN)
    with ThreadPoolExecutor(8) as pool:
        places = list(pool.map(lambda n: kept.begin("j.doe", "answering", "c1", f"k{n}", question="q", domain=DOMAIN).seq,
                               range(16)))
    assert sorted(places) == list(range(2, 18))


def test_reads_are_bounded_and_a_conversation_keeps_its_latest_turns(monkeypatch):
    monkeypatch.setattr("ihub_semantic.conversation_store.TURNS_KEPT", 20)
    monkeypatch.setattr("ihub_semantic.conversation_store.TEXT_LIMIT", 50)
    kept = current()
    for n in range(30):
        asked(kept, str(n), f"question {n} " + "x" * 200)
    earlier, total = kept.earlier("j.doe", "answering", "c1", limit=4)
    assert total == 20 and [t.key for t in earlier] == ["26", "27", "28", "29"] and len(earlier[0].question) == 50
    # A plan is kept whole or not at all.
    place = kept.begin("j.doe", "answering", "c1", "big", question="big", domain=DOMAIN)
    kept.finish("j.doe", "answering", "c1", "big", place.attempt, status="ok", outcome="ok",
                plan={"type": "rows", "dataset": "licenses", "columns": ["c" * 60]})
    assert kept.earlier("j.doe", "answering", "c1", limit=1)[0][0].plan is None
    # Only the current domain's turns continue a question asked of it.
    asked(kept, "other", "variants", domain="clinvar")
    assert "other" not in [t.key for t in kept.earlier("j.doe", "answering", "c1", limit=50, domain=DOMAIN)[0]]
    with kept._conn() as c:
        if c.database.dialect == "sqlite":  # the other databases read the same primary key, and plan it themselves
            plan = " ".join(row[3] for row in c.driver(
                "EXPLAIN QUERY PLAN SELECT seq FROM conversation_turns WHERE conversation=? AND seq<? ORDER BY seq DESC LIMIT ?", (1, 9, 4)))
            assert "SCAN" not in plan


def test_idle_conversations_are_pruned_and_a_reset_clears_them(tmp_path):
    kept = SqlConversationStore(tmp_path / "conversations.db")
    asked(kept, "1", "old")
    with kept._conn(write=True) as c:
        c.driver("UPDATE conversations SET updated_at='2020-01-01T00:00:00.000Z'")
    asked(kept, "1", "new", session="c2")
    assert kept.prune(30) == 1
    assert kept.earlier("j.doe", "answering", "c1", limit=5) == ([], 0) and kept.earlier("j.doe", "answering", "c2", limit=5)[1] == 1
    asked(current(), "1", "before the reset")
    seed.reset()
    assert current().earlier("j.doe", "answering", "c1", limit=5) == ([], 0)


def last_added_to(kept, session, moment, author="j.doe"):
    """Say when a conversation was last added to, as its list orders by that."""
    with kept._conn(write=True) as c:
        c.execute(conversations.update().where(conversations.c.author == author, conversations.c.id == session)
                  .values(updated_at=moment))


def test_a_person_lists_their_own_conversations_a_page_at_a_time():
    kept = current()
    assert kept.listed("j.doe", "answering", limit=10) == ([], None, 0)
    for n in range(1, 6):
        asked(kept, "1", f"Question {n} " + "x" * 300, session=f"c{n}")
        asked(kept, "2", f"a follow-up of {n}", session=f"c{n}")
        last_added_to(kept, f"c{n}", f"2026-03-0{n}T10:00:00.000Z")
    asked(kept, "1", "someone else's", author="m.chen", session="c9")
    kept.begin("j.doe", "assistant", "c8", "1", question="another agent's")
    # The one added to last comes first, a page at a time, each called by the start of its first question.
    page, following, total = kept.listed("j.doe", "answering", limit=2)
    assert [c.id for c in page] == ["c5", "c4"] and total == 5 and following
    assert page[0].title == ("Question 5 " + "x" * 300)[:200] and page[0].updated_at == "2026-03-05T10:00:00.000Z"
    page, following, total = kept.listed("j.doe", "answering", limit=2, cursor=following)
    assert [c.id for c in page] == ["c3", "c2"] and total == 5
    page, following, _ = kept.listed("j.doe", "answering", limit=2, cursor=following)
    assert [c.id for c in page] == ["c1"] and following is None
    # Conversations added to at the same moment still page without a repeat or a gap.
    for n in (1, 2, 3):
        last_added_to(kept, f"c{n}", "2026-03-01T10:00:00.000Z")
    first, following, _ = kept.listed("j.doe", "answering", limit=4)
    rest, _, _ = kept.listed("j.doe", "answering", limit=4, cursor=following)
    assert sorted(c.id for c in first + rest) == ["c1", "c2", "c3", "c4", "c5"] and len(first) == 4
    # A question asked of an old conversation brings it back to the top.
    asked(kept, "3", "one more", session="c2")
    assert kept.listed("j.doe", "answering", limit=1)[0][0].id == "c2"
    for odd in ("not-a-cursor", conversation_store._cursor("2026", 10 ** 40), conversation_store._cursor("2026\0", 1)):
        with pytest.raises(ValueError, match="Unknown page cursor"):
            kept.listed("j.doe", "answering", limit=2, cursor=odd)
    # No more than a page's worth, whatever is asked for.
    assert len(kept.listed("j.doe", "answering", limit=10_000)[0]) == 5


def test_a_list_can_be_narrowed_to_a_domain_and_to_the_words_of_a_question():
    kept = current()
    asked(kept, "1", "Licenses terminated since September", session="c1")
    asked(kept, "2", "now only Ohio, 100% of them", session="c1")
    asked(kept, "1", "Pathogenic variants by gene", session="c2", domain="clinvar")
    asked(kept, "1", "How many producers hold a license_id?", session="c3")
    assert [c.id for c in kept.listed("j.doe", "answering", limit=10, domain="clinvar")[0]] == ["c2"]
    assert kept.listed("j.doe", "answering", limit=10, domain=DOMAIN)[2] == 2
    # Any question of the conversation finds it, whatever the case of its letters.
    assert [c.id for c in kept.listed("j.doe", "answering", limit=10, q="OHIO")[0]] == ["c1"]
    assert [c.id for c in kept.listed("j.doe", "answering", limit=10, q="variants", domain=DOMAIN)[0]] == []
    # What LIKE would read as a pattern is matched as it is written.
    assert [c.id for c in kept.listed("j.doe", "answering", limit=10, q="100%")[0]] == ["c1"]
    assert [c.id for c in kept.listed("j.doe", "answering", limit=10, q="license_id")[0]] == ["c3"]
    assert kept.listed("j.doe", "answering", limit=10, q="license%id") == ([], None, 0)
    assert kept.listed("j.doe", "answering", limit=10, q="[a-z]") == ([], None, 0)


def test_a_conversation_is_opened_a_page_of_turns_at_a_time():
    kept = current()
    for n in range(1, 8):
        asked(kept, f"k{n}", f"question {n}", rows=n)
    found, page, total = kept.read("j.doe", "answering", "c1", limit=3)
    assert (found.id, found.title, total) == ("c1", "question 1", 7)
    assert [(t.key, t.seq, t.row_count) for t in page] == [("k5", 5, 5), ("k6", 6, 6), ("k7", 7, 7)]
    assert all(t.asked_at and t.plan == PLAN and t.outcome == "ok" for t in page)
    # The turns before the earliest one shown, and nothing before the first.
    assert [t.key for t in kept.read("j.doe", "answering", "c1", limit=3, before=page[0].seq)[1]] == ["k2", "k3", "k4"]
    assert kept.read("j.doe", "answering", "c1", limit=3, before=1)[1:] == ([], 7)
    assert len(kept.read("j.doe", "answering", "c1", limit=10_000)[1]) == 7
    # Someone else, another agent or an id nobody used has no such conversation.
    for author, agent, session in (("m.chen", "answering", "c1"), ("j.doe", "assistant", "c1"), ("j.doe", "answering", "c2")):
        assert kept.read(author, agent, session, limit=3) == (None, [], 0)


def test_a_turn_names_the_run_whose_answer_it_holds():
    kept = current()
    mine = ("j.doe", "answering", "c1", "1")
    first = kept.begin(*mine, question="Licenses by state", domain=DOMAIN, run_id="RUN-1")
    assert kept.get(*mine).run_id == "RUN-1"
    # While the turn holds no answer it names its latest attempt, which is where its trace is.
    again = kept.begin(*mine, question="Licenses by state", domain=DOMAIN, run_id="RUN-2")
    assert kept.get(*mine).run_id == "RUN-2"
    assert not kept.finish(*mine, first.attempt, status="ok", plan=PLAN, outcome="ok", row_count=3, run_id="RUN-1")
    assert kept.finish(*mine, again.attempt, status="ok", plan=PLAN, outcome="ok", row_count=3, run_id="RUN-2")
    # A refinement that is stopped never finishes: the turn still holds the earlier answer, and still names its run.
    stopped = kept.begin(*mine, question="Licenses by state", domain=DOMAIN, run_id="RUN-3")
    assert kept.get(*mine).run_id == "RUN-2" and kept.get(*mine).row_count == 3
    # The attempt whose answer is kept is the one the turn names from then on.
    assert kept.finish(*mine, stopped.attempt, status="ok", plan=PLAN, outcome="ok", row_count=9, run_id="RUN-3")
    assert (kept.get(*mine).run_id, kept.get(*mine).row_count) == ("RUN-3", 9)
    assert kept.read("j.doe", "answering", "c1", limit=5)[1][0].run_id == "RUN-3"


def test_a_person_deletes_their_own_conversation():
    kept = current()
    asked(kept, "1", "Licenses terminated since September")
    asked(kept, "2", "now only Ohio")
    asked(kept, "1", "another of mine", session="c2")
    asked(kept, "1", "someone else's", author="m.chen")
    assert not kept.delete("j.doe", "assistant", "c1") and not kept.delete("j.doe", "answering", "c7")
    assert kept.delete("j.doe", "answering", "c1") and not kept.delete("j.doe", "answering", "c1")
    assert [c.id for c in kept.listed("j.doe", "answering", limit=10)[0]] == ["c2"]
    assert kept.read("j.doe", "answering", "c1", limit=5) == (None, [], 0) and kept.get("j.doe", "answering", "c1", "1") is None
    # The same id from someone else is theirs, and stays.
    assert kept.read("m.chen", "answering", "c1", limit=5)[2] == 1
    # The id is free again: a question asked with it starts a conversation from nothing.
    assert asked(kept, "1", "afresh").seq == 1 and kept.earlier("j.doe", "answering", "c1", limit=5)[1] == 1


# ---------------------------------------------------------------- what is shown again

def test_the_window_keeps_the_latest_turns_whole_then_excerpts_then_counts_the_rest():
    units = [Unit(f"question {n}", (f"reply {n} " + "detail " * 40,)) for n in range(12)]
    shown = conversation.window(units, HistoryBudget(turns=2, turn_tokens=200, tokens=1000), tokens)
    assert [s.form for s in shown.shown] == ["excerpt"] * 6 + ["whole"] * 2
    assert shown.shown[-1].question == "question 11" and shown.omitted == 4 and shown.tokens <= 1000
    assert all(tokens(s.question) + tokens(s.answer) <= conversation.EXCERPT_TOKENS * 2 for s in shown.shown[:6])
    # The turn budget cuts one long turn at a word and says so; the session budget drops the oldest first.
    long = [Unit("Why is this late?", ("word " * 2000,))]
    cut = conversation.window(long, HistoryBudget(3, 100, 1000), tokens).shown[0]
    assert cut.form == "shortened" and cut.tokens <= 100 and cut.answer.endswith("of 10,000 characters)")
    assert cut.question == "Why is this late?" and not cut.answer.split(" … ")[0].endswith("wor")
    tight = conversation.window(units, HistoryBudget(5, 200, 250), tokens)
    assert tight.sent < 5 and tight.tokens <= 250 and tight.omitted == 12 - tight.sent
    assert tight.shown[-1].question == "question 11"
    # Less room in the request than the session budget is the limit; none of either shows nothing.
    assert conversation.window(units, HistoryBudget(5, 200, 5000), tokens, room=120).tokens <= 120
    assert conversation.window(units, HistoryBudget(0, 200, 5000), tokens).counts() == {
        "sent": 0, "shortened": 0, "omitted": 12, "tokens": 0}
    assert conversation.window(units[:3], HistoryBudget(5, 200, 5000), tokens, total=40).omitted == 37


def test_a_plan_is_shown_whole_then_in_brief_and_never_cut_part_way():
    wide = {"type": "rows", "dataset": "licenses", "columns": [f"column_{n}" for n in range(80)],
            "filters": [{"field": "state", "values": ["OH"]}], "count": {"group_by": ["status"]}}
    turns = [Turn(1, "1", "ok", "Licenses in Ohio by status", plan=wide, outcome="ok", row_count=12),
             Turn(2, "2", "unanswered", "and the weather?", outcome="declined"),
             Turn(3, "3", "ok", "Approved count", plan={"type": "verified", "query": "active_licenses"}, outcome="ok", row_count=1)]
    units = conversation.answer_units(turns)
    whole = conversation.window(units, HistoryBudget(5, 2000, 4000), tokens).shown
    assert json.loads(whole[0].answer.split("\n")[0].removeprefix("Plan: ")) == wide
    assert whole[1].answer == "Outcome: declined: the catalog could not answer it"
    assert whole[2].answer == "Plan: the approved query active_licenses\nOutcome: 1 rows"
    brief = conversation.window(units[:1], HistoryBudget(5, 80, 4000), tokens).shown[0]
    assert brief.form == "shortened"
    assert brief.answer == "Plan (in brief): rows of licenses; counted by status; filtered on state\nOutcome: 12 rows"
    alone = conversation.window(units[:1], HistoryBudget(5, 64, 4000), lambda text: tokens(text) * 3).shown[0]
    assert (alone.question, alone.answer) == ("Licenses in Ohio by status", "")
    # What was planned is kept without defaults or the planner's notes for its own trace.
    from ihub_semantic.semantic_query import parse_query
    typed = parse_query({"dataset": "licenses", "filters": [{"field": "state", "values": ["OH"], "resolved_from": '"Ohio"'}]})
    assert conversation.compact_plan(typed) == {"type": "rows", "dataset": "licenses", "filters": [{"field": "state", "values": ["OH"]}]}
    # A count without groups is kept: it is all that says the turn counted rows.
    counted = conversation.compact_plan(parse_query({"dataset": "licenses", "count": {}, "columns": [], "related": []}))
    assert counted == {"type": "rows", "dataset": "licenses", "count": {}}
    assert conversation.compact_plan({"dataset": "licenses", "count": {"group_by": []}, "filters": None}) == counted
    assert conversation.plan_line(counted) == "rows of licenses; counted"


def test_messages_group_into_turns_even_when_they_do_not_alternate():
    messages = [{"role": "assistant", "content": "Welcome"}, {"role": "user", "content": "one"},
                {"role": "user", "content": "two"}, {"role": "assistant", "content": "a"}, {"role": "assistant", "content": "b"}]
    assert conversation.units_of(messages) == [Unit("", ("Welcome",)), Unit("one", ("",)), Unit("two", ("a\n\nb",))]
    stored = [Turn(1, "1", "ok", "one", "first reply"), Turn(2, "2", "failed", "two")]
    assert conversation.messages_of(stored) == [
        {"role": "user", "content": "one"}, {"role": "assistant", "content": "first reply"},
        {"role": "user", "content": "two"}, {"role": "assistant", "content": conversation.NO_REPLY}]


def test_history_settings_are_validated():
    env = {"ANSWERING_HISTORY_TURNS": "2", "ANSWERING_HISTORY_TURN_TOKENS": "300", "ANSWERING_HISTORY_TOKENS": "900",
           "ASSISTANT_HISTORY_TURNS": "0", "IHUB_CONVERSATION_RETENTION_DAYS": "7"}
    settings = Settings.from_env(env)
    assert settings.answering_history == HistoryBudget(2, 300, 900) and settings.assistant_history.turns == 0
    assert settings.conversation_retention_days == 7
    defaults = Settings.from_env({})
    assert defaults.assistant_history == HistoryBudget(3, 1500, 6000) and defaults.answering_history == HistoryBudget(5, 400, 2000)
    assert defaults.conversation_retention_days == 30
    assert Settings.from_env({"IHUB_CONVERSATION_RETENTION_DAYS": "never"}).conversation_retention_days is None
    for bad in ({"ANSWERING_HISTORY_TURNS": "51"}, {"ASSISTANT_HISTORY_TURN_TOKENS": "10"}, {"ASSISTANT_HISTORY_TURNS": "many"},
                {"ANSWERING_HISTORY_TURN_TOKENS": "500", "ANSWERING_HISTORY_TOKENS": "400"},
                {"IHUB_CONVERSATION_RETENTION_DAYS": "0"}):
        with pytest.raises(ValueError):
            Settings.from_env(bad)


# ---------------------------------------------------------------- the answering agent

def test_a_follow_up_is_planned_with_the_earlier_turns_and_their_dataset():
    fake = FakeChatModel([reply({**PLAN, "count": {"group_by": ["status"]}, "uses_conversation": True})])
    history = thread("Licenses terminated since 1 September 2025")
    with ai.use(ai.Services(chat=fake)):
        planned = plan_question("now by status", store.published_model(), DOMAIN, prefer_llm=True, history=history)
    system, user = (m.text for m in fake.requests[0].messages)
    assert system.endswith(CONTINUES)
    block = user[user.index("Conversation so far"):user.index("Question: now by status")]
    assert "Q: Licenses terminated since 1 September 2025" in block and "Outcome: 3 rows" in block
    assert json.loads(block.split("Plan: ")[1].split("\n")[0]) == PLAN
    # The flag is said about the plan, and is not part of the typed query.
    assert planned["planner"] == "llm" and planned["query"].count.group_by == ["status"]
    assert planned["conversation"] == {"sent": 1, "shortened": 0, "omitted": 0, "tokens": planned["conversation"]["tokens"], "used": True}
    # A short follow-up ranks nothing well: the earlier plan's dataset is described in full all the same.
    assert planned["llm"]["datasets"][0] == "licenses" and planned["routing"]["carried"] == ["dataset:licenses"]


def test_a_follow_up_carries_the_dataset_an_earlier_plan_grouped_across_a_relationship():
    model = store.published_model()
    grouped = {"type": "rows", "dataset": "contracts", "count": {"group_by": ["contracts_held_by.home_state"]}}
    turns = [Turn(1, "1", "ok", "Contracts by the producer's home state", plan=grouped, outcome="ok", row_count=5)]
    history = conversation.Thread("answering", "j.doe", "c1", "next", earlier=turns, total=1)
    fake = FakeChatModel([reply({**grouped, "uses_conversation": True})])
    with ai.use(ai.Services(chat=fake)):
        planned = plan_question("and the same again", model, DOMAIN, prefer_llm=True, history=history)
    # The dataset the group reads is described in full beside the plan's own, though no step names it.
    assert planned["routing"]["carried"] == ["dataset:contracts", "dataset:producers"]
    assert planned["llm"]["datasets"][0] == "producers"  # contracts are another domain's
    measured = [Turn(1, "1", "ok", "Active licenses by home state", outcome="ok", row_count=5,
                     plan={"type": "metric", "metrics": ["active_licenses"], "dimensions": ["producers.home_state"]})]
    history = conversation.Thread("answering", "j.doe", "c1", "next", earlier=measured, total=1)
    with ai.use(ai.Services(chat=FakeChatModel([reply({"type": "rows", "dataset": "licenses", "uses_conversation": True})]))):
        planned = plan_question("list them", model, DOMAIN, prefer_llm=True, history=history)
    assert planned["routing"]["carried"] == ["dataset:licenses", "dataset:producers"]


def test_a_question_asked_on_its_own_is_planned_from_the_same_prompt_as_before():
    prompts = []
    for history in (None, conversation.Thread("answering", "j.doe", "c1", "1")):
        fake = FakeChatModel([reply({"type": "rows", "dataset": "licenses"})])
        with ai.use(ai.Services(chat=fake)):
            planned = plan_question("five licenses", store.published_model(), DOMAIN, prefer_llm=True, history=history)
        prompts.append([m.text for m in fake.requests[0].messages])
        assert planned["conversation"] is None and "carried" not in planned["routing"]
    assert prompts[0] == prompts[1] and CONTINUES not in prompts[0][0] and "Conversation so far" not in prompts[0][1]


def test_a_conversation_never_makes_the_request_too_large(monkeypatch):
    """Past the room the rest of the prompt leaves, the conversation shrinks: the question is still planned by the model."""
    history = thread(*(f"Licenses terminated since {n} September 2025 " + "and more " * 30 for n in range(1, 9)))
    monkeypatch.setenv("ANSWERING_HISTORY_TOKENS", "100000")
    monkeypatch.setenv("ANSWERING_HISTORY_TURN_TOKENS", "50000")
    monkeypatch.setenv("ANSWERING_HISTORY_TURNS", "8")
    plain = FakeChatModel([reply(PLAN)])
    with ai.use(ai.Services(chat=plain)):
        plan_question("now by status", store.published_model(), DOMAIN, prefer_llm=True)
    alone = plain.count_tokens(plain.requests[0]).tokens
    monkeypatch.setenv("ASSISTANT_INPUT_TOKEN_BUDGET", str(alone + 1024 + 500))
    fake = FakeChatModel([reply(PLAN)])
    with ai.use(ai.Services(chat=fake)):
        planned = plan_question("now by status", store.published_model(), DOMAIN, prefer_llm=True, history=history)
    assert planned["planner"] == "llm" and 0 < planned["conversation"]["sent"] < 8
    assert planned["conversation"]["omitted"] == 8 - planned["conversation"]["sent"]
    assert "earlier turns are not shown" in fake.requests[0].messages[-1].text


def test_the_rules_read_a_question_on_its_own_and_say_so():
    planned = plan_question("licenses terminated since 1 September 2025", store.published_model(), DOMAIN,
                            history=thread("How many licenses"))
    assert planned["planner"] == "rules" and planned["notes"][-1] == READ_ALONE
    alone = plan_question("licenses terminated since 1 September 2025", store.published_model(), DOMAIN)
    assert READ_ALONE not in alone["notes"]


def ask(http, question, turn, **more):
    return http.post("/api/ask", json={"domain": DOMAIN, "question": question, "session": "verify-9", "turn": turn, **more}).json()


def test_verify_answers_a_follow_up_with_the_conversation_the_server_kept():
    http = TestClient(app)
    fake = FakeChatModel([reply(PLAN), reply({**PLAN, "count": {"group_by": ["status"]}, "uses_conversation": True}),
                          reply(PLAN)])
    with ai.use(ai.Services(chat=fake)):
        first = ask(http, "Licenses terminated since 1 September 2025", "1",
                    overrides=[{"element": "relationship:license_has_product_lines", "use": "exclude"}])
        second = ask(http, "now by status", "2")
        # Asking the first turn again reads only what came before it: nothing.
        again = ask(http, "Licenses terminated since 1 September 2025", "1")
    assert first["conversation"] == {"sent": 0, "shortened": 0, "omitted": 0, "tokens": 0, "used": False, "stored": True}
    assert second["conversation"]["sent"] == 1 and second["conversation"]["used"] and second["conversation"]["stored"]
    assert "Q: Licenses terminated since 1 September 2025" in fake.requests[1].messages[-1].text
    assert "Conversation so far" not in fake.requests[2].messages[-1].text and again["conversation"]["sent"] == 0
    stored = current().earlier("j.doe", "answering", "verify-9", limit=5)[0]
    assert [(t.key, t.outcome, t.row_count) for t in stored] == [("1", "ok", again["row_count"]), ("2", "ok", second["row_count"])]
    # What is kept is the plan as it was made: this answer's override and the planner's notes are not carried on.
    assert stored[0].plan == PLAN and [t.continued for t in stored] == [False, True]
    # The run says what the turn was shown, and keeps the questions and plans as content, not in its record.
    run = run_store.get(second["run_id"])
    assert run["meta"]["facts"]["conversation"] == second["conversation"] and run["meta"]["input"]["turn"] == "2"
    step = next(s for s in run["meta"]["steps"] if s["name"] == "Conversation")
    assert step["detail"]["sent"] == 1 and step["detail"]["carried"] == ["dataset:licenses"]
    assert "terminated" not in json.dumps(run["meta"]["steps"]) and "terminated" in json.dumps(run["content"])


def test_another_person_or_no_turn_reads_no_conversation():
    http = TestClient(app)
    fake = FakeChatModel(lambda request: reply(PLAN))
    with ai.use(ai.Services(chat=fake)):
        ask(http, "Licenses terminated since 1 September 2025", "1")
        other = http.post("/api/ask", json={"domain": DOMAIN, "question": "now by status", "session": "verify-9", "turn": "2"},
                          headers={"X-User": "m.chen", "X-Role": "viewer"}).json()
        plain = http.post("/api/ask", json={"domain": DOMAIN, "question": "now by status", "session": "verify-9"}).json()
    assert other["conversation"]["sent"] == 0 and "conversation" not in plain
    assert all("Conversation so far" not in request.messages[-1].text for request in fake.requests[1:])
    assert http.post("/api/ask", json={"domain": DOMAIN, "question": "q", "turn": "1"}).status_code == 422
    assert http.post("/api/assistant", json={"messages": [{"role": "user", "content": "q"}], "turn": "1"}).status_code == 422
    assert http.post("/api/assistant", json={"session": "s", "turn": "1", "messages": [
        {"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}, {"role": "user", "content": "c"}]}).status_code == 422


def test_a_follow_up_is_not_saved_as_a_test():
    """A test asks its question alone, so the server refuses one whose answer was planned from the turns before it."""
    http = TestClient(app)
    follow_up = "licenses terminated since 1 October 2025"
    fake = FakeChatModel([reply(PLAN), reply({**PLAN, "uses_conversation": True})])
    with ai.use(ai.Services(chat=fake)):
        ask(http, "Licenses terminated since 1 September 2025", "1")
        assert ask(http, follow_up, "2")["conversation"]["used"]

    def save(question, **more):
        return http.post("/api/examples", json={"domain": DOMAIN, "question": question, **more.pop("body", {})}, **more)
    refused = save(follow_up, body={"session": "verify-9", "turn": "2"})
    assert refused.status_code == 400 and "does not stand on its own" in refused.json()["detail"]
    # The turn before it stood on its own.
    assert save("Licenses terminated since 1 September 2025", body={"session": "verify-9", "turn": "1"}).status_code == 200
    # Nothing is known of a question sent alone, of a turn nobody asked, or of another person's conversation.
    assert save(follow_up).status_code == 200
    assert save(follow_up, body={"session": "verify-9", "turn": "7"}).status_code == 200
    assert save(follow_up, body={"session": "verify-9", "turn": "2"},
                headers={"X-User": "m.chen", "X-Role": "developer"}).status_code == 200
    assert save(follow_up, body={"turn": "2"}).status_code == 422


def test_a_follow_up_the_model_declines_still_says_what_it_was_shown():
    http = TestClient(app)
    fake = FakeChatModel([reply(PLAN), reply({"type": "none", "reason": "Nothing here holds the weather."})])
    with ai.use(ai.Services(chat=fake)):
        ask(http, "Licenses terminated since 1 September 2025", "1")
        declined = ask(http, "and the weather that day", "2")
    assert declined["unanswerable"] and "weather" in declined["error"]
    assert declined["conversation"] == {"sent": 1, "shortened": 0, "omitted": 0, "tokens": declined["conversation"]["tokens"],
                                        "used": False, "stored": True}
    assert declined["conversation"]["tokens"] > 0
    assert run_store.get(declined["run_id"])["meta"]["facts"]["conversation"] == declined["conversation"]
    turn = current().get("j.doe", "answering", "verify-9", "2")
    assert turn.status == "unanswered" and not turn.continued


def test_an_answer_the_person_stopped_leaves_the_stored_turn(monkeypatch):
    http = TestClient(app)
    ask(http, "How many licenses", "1")
    before = current().earlier("j.doe", "answering", "verify-9", limit=5)[0]
    monkeypatch.setattr(progress, "cancelled", lambda: True)
    stopped = ask(http, "How many licenses", "1", route="catalog")
    assert not stopped["conversation"]["stored"]
    assert current().earlier("j.doe", "answering", "verify-9", limit=5)[0] == before


def test_turning_history_off_stores_and_shows_nothing(monkeypatch):
    monkeypatch.setenv("ANSWERING_HISTORY_TURNS", "0")
    http = TestClient(app)
    fake = FakeChatModel(lambda request: reply(PLAN))
    with ai.use(ai.Services(chat=fake)):
        ask(http, "Licenses terminated since 1 September 2025", "1")
        second = ask(http, "now by status", "2")
    assert "conversation" not in second and "Conversation so far" not in fake.requests[1].messages[-1].text
    assert not config.CONVERSATIONS_DB.exists() or current().earlier("j.doe", "answering", "verify-9", limit=5) == ([], 0)
    assert http.get("/api/status").json()["conversations"] == {"assistant": 3, "answering": 0, "retention_days": None}


def test_a_store_that_fails_costs_the_context_not_the_answer(monkeypatch):
    class Broken:
        def begin(self, *args, **kwargs):
            raise OSError("database is locked")
    with ai.use(ai.Services(conversations=Broken())):
        answer = ask(TestClient(app), "How many licenses", "1")
    assert answer["row_count"] and answer["conversation"] == {
        "sent": 0, "shortened": 0, "omitted": 0, "tokens": 0, "used": False, "stored": False}


# ---------------------------------------------------------------- the modeling assistant

def say(text, turn, fake, session="panel-1"):
    with ai.use(ai.Services(chat=fake)):
        return assistant.chat([{"role": "user", "content": text}], STATUS, None, DEV, session=session, turn=turn)


def test_the_assistant_reads_a_message_with_the_turns_the_server_kept():
    fake = FakeChatModel([reply("Status holds the license state."), reply("Yes, 7011 is active.")])
    say("Explain the status field", "1", fake)
    out = say("Is 7011 one of its codes?", "2", fake)
    sent = [(m.role, m.text) for m in fake.requests[1].messages[1:]]
    assert sent == [("user", "Explain the status field"), ("assistant", "Status holds the license state."),
                    ("user", "Is 7011 one of its codes?")]
    assert out["context_budget"]["history"] == {"turns": 1, "shortened": 0, "excerpts": 0, "omitted": 0}
    run = run_store.get(out["run_id"])
    assert run["meta"]["input"]["turn"] == "2" and "history" not in run["meta"]["input"]
    # Retry asks the same turn again: it replaces that reply and reads only what came before it.
    again = FakeChatModel([reply("7011 means active.")])
    say("Is 7011 one of its codes?", "2", again)
    assert [m.text for m in again.requests[0].messages[1:]] == [
        "Explain the status field", "Status holds the license state.", "Is 7011 one of its codes?"]
    assert [t.answer for t in current().earlier("j.doe", "assistant", "panel-1", limit=5)[0]] == [
        "Status holds the license state.", "7011 means active."]


def test_a_turn_that_fails_is_kept_as_a_question_with_no_reply():
    with pytest.raises(RuntimeError):
        say("Explain the status field", "1", FakeChatModel([RuntimeError("boom")]))
    fake = FakeChatModel([reply("Here it is.")])
    say("Try again in one line", "2", fake)
    assert [(m.role, m.text) for m in fake.requests[0].messages[1:]] == [
        ("user", "Explain the status field"), ("assistant", conversation.NO_REPLY), ("user", "Try again in one line")]
    assert [t.status for t in current().earlier("j.doe", "assistant", "panel-1", limit=5)[0]] == ["failed", "ok"]


def test_a_long_stored_conversation_is_read_in_bounds(monkeypatch):
    kept = current()
    for n in range(40):
        place = kept.begin("j.doe", "assistant", "panel-1", f"t{n}", question=f"Question {n}: " + "past detail " * 300)
        kept.finish("j.doe", "assistant", "panel-1", f"t{n}", place.attempt, status="ok", answer=f"Reply {n}: " + "more detail " * 300)
    read = []
    earlier = kept.earlier
    monkeypatch.setattr(kept, "earlier", lambda *args, **kwargs: read.append(kwargs["limit"]) or earlier(*args, **kwargs))
    fake = FakeChatModel([reply("Understood.")])
    out = say("Explain current status mappings", "now", fake)
    history = out["context_budget"]["history"]
    assert read == [3 + conversation.EXCERPTS]
    assert history == {"turns": 3, "shortened": 3, "excerpts": 6, "omitted": 31} and out["context_budget"]["history_summarized"]
    assert "Conversation history (31 older turns)" in out["context_budget"]["omitted"]
    messages = fake.requests[0].messages
    assert messages[-1].text == "Explain current status mappings" and "Question 39" in messages[-3].text
    budget = conversation.policy("assistant")
    assert sum(tokens(m.text) for m in messages[2:-1]) <= budget.turns * budget.turn_tokens + 60


def test_without_a_turn_the_request_carries_its_own_conversation():
    fake = FakeChatModel([reply("Yes.")])
    with ai.use(ai.Services(chat=fake)):
        out = assistant.chat([{"role": "user", "content": "one"}, {"role": "assistant", "content": "first reply"},
                              {"role": "user", "content": "two"}], STATUS, None, DEV, session="panel-2")
    assert [m.text for m in fake.requests[0].messages[1:]] == ["one", "first reply", "two"]
    assert current().earlier("j.doe", "assistant", "panel-2", limit=5) == ([], 0)
    assert len(run_store.get(out["run_id"])["meta"]["input"]["history"]) == 3
