"""Check this machine's Copilot sign-in: `python -m ihub_copilot` lists the models it offers with their prices,
and `--ask` makes one call. It prints the account's login and never a token."""
import argparse
import sys

from ihub_core import ChatRequest, Message, ProviderError

from . import CopilotChat, machine_runtime


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ihub_copilot", description=__doc__)
    parser.add_argument("--ask", metavar="QUESTION", help="send one question and print the reply and its usage")
    parser.add_argument("--model", help="the model to ask (default: the cheapest one offered)")
    args = parser.parse_args(argv)
    runtime = machine_runtime()
    try:
        status = runtime.run(runtime.status(), timeout=120)
        if not status["signed_in"]:
            print(f"Not signed in to GitHub Copilot in {runtime.home}. Run: copilot login")
            return 1
        print(f"Signed in to {status['host']} as {status['login']}")
        models = runtime.run(runtime.models(), timeout=60)
        print(f"{len(models)} models (US dollars per million tokens: input, cached input, output)")
        for model in models:
            price = (f"{model.prices.input:>8.2f} {model.prices.cached_input:>8.2f} {model.prices.output:>8.2f}"
                     if model.prices else "       no price listed     ")
            note = "" if model.enabled else "  (not enabled for this account)"
            print(f"  copilot:{model.id:<24} {price}  {model.context_window or '?':>9} tokens{note}")
        if args.ask:
            priced = [m for m in models if m.enabled and m.prices]
            name = args.model or (min(priced, key=lambda m: m.prices.input).id if priced else models[0].id)
            reply = CopilotChat(name, runtime=runtime).complete(ChatRequest((Message.from_text("user", args.ask),)))
            print(f"\ncopilot:{name}: {reply.message.text}")
            print(f"{reply.usage.input_tokens} tokens in, {reply.usage.output_tokens} out")
        return 0
    except ProviderError as exc:
        print(f"GitHub Copilot: {exc}", file=sys.stderr)
        return 1
    finally:
        runtime.close()


if __name__ == "__main__":
    sys.exit(main())
