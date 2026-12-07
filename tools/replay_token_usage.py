"""Compare pre-migration byte accounting with an actual two-turn workbench conversation."""
from dataclasses import replace
import os
from tempfile import TemporaryDirectory


def main():
    if os.environ.get("IHUB_LIVE_TOKEN_REPLAY") != "1":
        raise SystemExit("Set IHUB_LIVE_TOKEN_REPLAY=1 to call the configured chat provider with synthetic licensing data.")
    with TemporaryDirectory(prefix="ihub-token-replay-") as directory:
        # Configuration and database paths are selected at import time.
        os.environ.update(CATALOG_PROFILE="licensing", CATALOG_SOURCE="sqlite", CATALOG_DATA_DIR=directory)
        from catalog_api.settings import Settings
        from catalog_api.wiring import open_services
        from ihub_semantic import assistant, seed
        from ihub_semantic.budgets import payload_bytes

        settings = replace(Settings.from_env(), embedding_model=None, capture_content=False, run_content=False)
        with open_services(settings) as services:
            chat = services.chat
            if not chat or not chat.capabilities.tools:
                raise SystemExit("Configure a chat model with tool support for this replay.")
            seed.reset()
            previous_bytes = []
            complete = chat.complete

            def measured(request):
                # Reproduce the original neutral-message and tool framing on exactly the request being sent.
                previous_bytes.append(payload_bytes(request.messages) + payload_bytes(request.tools) + 160)
                return complete(request)

            chat.complete = measured
            wb = {"sql": "SELECT COUNT(a.AGENT_AGENCY_LIC_ID_C) FROM PRODUCER_LICENSES a "
                         "WHERE a.LIC_STATUS IN ('A', 'P')", "dialect": "tsql", "question": "Active licenses count"}
            history, change_set = [], None
            print("Turn | Call | Former byte estimate | Corrected tokens | Reported input | Method", flush=True)
            for turn, prompt in enumerate((
                    "Explain why the Producer Licenses dataset has no row meaning in this query.",
                    "I want AGENT_AGENCY_LIC_ID_C to indicate one producer license line."), 1):
                previous_bytes.clear()
                history.append({"role": "user", "content": prompt})
                out = assistant.chat(history, {"domain": "producer_licensing"}, change_set,
                                     {"name": "j.doe", "role": "developer"}, workbench=wb)
                budget = out["context_budget"]
                rows = [row for row in budget["calls"] if row["operation"] == "chat"]
                for i, (old, row) in enumerate(zip(previous_bytes, rows, strict=True), 1):
                    print(f"{turn} | {i} | {old} | {row['estimated_input']} | {row['input_tokens']} | {row['method']}")
                print(f"Turn {turn}: {budget['stop_reason']}, {budget.get('continuation_restarts', 0)} restarts, "
                      f"{len(out['proposals'])} pending proposals, capacity {budget['limit']} tokens.", flush=True)
                if budget["stop_reason"] != "completed":
                    raise SystemExit("Replay stopped before the turn completed. See the reported stop reason.")
                history.append({"role": "assistant", "content": out["reply"]})
                change_set = out["change_set_id"]


if __name__ == "__main__":
    main()
