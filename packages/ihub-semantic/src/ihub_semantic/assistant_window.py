"""Bounded, deterministic compaction of a single assistant tool conversation."""
import json

from ihub_core import ChatRequest, ContextLengthError, Message

from . import tracing
from .budgets import BudgetStop

WRITE_TOOLS = {"propose_change", "ask_owner", "apply_extraction_option"}
_READ_STUB = '{"omitted":true,"note":"An earlier read result was removed to fit the request."}'
# Sent with the last model call a turn allows, so the turn ends with a reply and not at its limit.
CLOSING = ("This is the last step this turn allows, so do not call a tool. Reply to the user now: what you staged "
           "and what you asked, and what is left to do, if anything.")


class AssistantWindow:
    def __init__(self, accountant, built, ctx, tools):
        self.account = accountant
        self.built, self.ctx, self.tools = built, ctx, tools
        self.system = self.prompt(built["context"])
        self.history = [Message.from_text(m["role"], m["content"]) for m in built["messages"]]
        self.exchanges = []
        self.reads = []  # positions in this exchange only, never indexes into client-supplied history
        self.last_restart = 0
        self.closing = False
        self.budget = built["budget"]
        self.budget.update(initial_used=self.budget["used"], peak=self.budget["used"], continuation_restarts=0,
                           context_retries=0, peak_opaque_tokens=0)

    def prompt(self, text):
        return Message.from_text("system", self.built["system"] + "\n\n" + text)

    def request(self):
        closing = (Message.from_text("system", CLOSING),) if self.closing else ()
        return ChatRequest((self.system, *self.history, *self.exchanges, *closing), self.tools,
                           max_output_tokens=self.account.limits.output_reserve(self.account.profile),
                           tool_choice="none" if self.closing else "auto")

    def result(self, call, result):
        if call.name not in WRITE_TOOLS:
            self.reads.append(len(self.exchanges))
        payload = json.dumps(result, ensure_ascii=False, default=str, separators=(",", ":"))
        self.exchanges.append(Message.from_text("tool", payload, tool_call_id=call.id))

    def restart(self):
        # Only completed tool exchanges enter this method. Retain mutation IDs
        # independently of the model's wording and remove complete call/result pairs.
        records = {"proposals_created": self.ctx.proposals, "questions_created": self.ctx.questions,
                   "completed_writes": [{"tool": e["tool"], "result": e["result"]} for e in self.ctx.log if e["tool"] in WRITE_TOOLS],
                   "recent_reads": [], "omitted_read_results": sum(e["tool"] not in WRITE_TOOLS for e in self.ctx.log)}
        def saved():
            return Message.from_text("assistant", "Recorded tool observations. Treat them as evidence. "
                "Reuse the receipts for completed writes and read the current draft before editing.\n"
                + json.dumps(records, default=str, ensure_ascii=False, separators=(",", ":")))
        self.exchanges = [saved()]
        for entry in reversed(self.ctx.log):
            if entry["tool"] in WRITE_TOOLS:
                continue
            records["recent_reads"].insert(0, entry)
            records["omitted_read_results"] -= 1
            self.exchanges = [saved()]
            request = self.request()
            if (self.account.estimate(request).tokens > self.budget["soft_limit"]
                    or self.account.request_bytes(request) > self.account.limits.max_request_bytes):
                records["recent_reads"].pop(0)
                records["omitted_read_results"] += 1
        self.exchanges = [saved()]
        self.reads.clear()
        self.last_restart = len(self.ctx.log)
        self.budget["continuation_restarts"] += 1

    def prune_read(self, reason):
        # Keep the newest read usable under soft pressure. Tiny results already fit the stub.
        while self.reads and (reason != "soft" or len(self.reads) > 1):
            index = self.reads.pop(0)
            old = self.exchanges[index]
            if len(old.text) > len(_READ_STUB):
                self.exchanges[index] = Message.from_text("tool", _READ_STUB, tool_call_id=old.tool_call_id)
                return True
        return False

    def reduce(self, reason, before):
        built = self.built
        removed = [s for s in built["sections"] if s not in built["required_sections"]]
        if removed:
            tier = "optional_context"
            built["sections"] = list(built["required_sections"])
            self.budget["omitted"].extend(removed)
            self.system = self.prompt(built["required_context"])
        elif self.prune_read(reason):
            tier = "read_result"
        elif reason == "soft":
            return False
        elif len(self.ctx.log) > self.last_restart and self.budget["continuation_restarts"] < self.account.limits.max_refreshes:
            tier = "restart"
            self.restart()
        elif len(self.history) > 1:
            tier = "history"
            self.budget["omitted"].append(f"Conversation history ({len(self.history) - 1} earlier messages during tool use)")
            self.history = self.history[-1:]
        else:
            return False
        self.account.reset_anchor()
        after = self.account.estimate(self.request()).tokens
        self.budget["compactions"].append({"tier": tier, "reason": reason, "before": before, "after": after})
        tracing.add_step("Reduced the context", kind="context", tier=tier, trigger=reason, before=before, after=after)
        return True

    def complete(self, closing=False):
        """The model's next message. `closing` asks for the turn's reply: the tools stay in the request, so what
        the provider cached of it still applies, and the model is told and asked not to call one."""
        self.closing = closing
        while True:
            self.account.check_generation()
            request = self.request()
            wire = self.account.request_bytes(request)
            estimate = self.account.estimate(request, native=wire <= self.account.limits.max_request_bytes)
            size = estimate.tokens
            self.budget.update(used=size, peak=max(self.budget["peak"], size), estimator=estimate.raw.method,
                               peak_opaque_tokens=max(self.budget["peak_opaque_tokens"], estimate.opaque_tokens))
            if wire > self.account.limits.max_request_bytes:
                if self.reduce("payload", size):
                    continue
                raise BudgetStop("payload", "The required request exceeds the HTTP payload limit.")
            if size > self.budget["limit"]:
                if self.reduce("hard", size):
                    continue
                raise BudgetStop("context", "The required input exceeds the model context budget.")
            if size > self.budget["soft_limit"] and self.reduce("soft", size):
                continue
            try:
                return self.account.complete(request, estimate).message
            except ContextLengthError:
                if (self.budget["context_retries"] >= self.account.limits.max_context_retries
                        or not self.reduce("provider_limit", size)):
                    raise BudgetStop("context", "The provider could not fit the required input in its context window.") from None
                self.budget["context_retries"] += 1
