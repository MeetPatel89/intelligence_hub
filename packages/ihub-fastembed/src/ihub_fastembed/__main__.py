"""`python -m ihub_fastembed` lists the models fastembed has; `--fetch` downloads one for a machine that will
run without the internet."""
import argparse
import os

from . import DEFAULT, FastEmbedder, _resolve


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m ihub_fastembed", description=__doc__)
    parser.add_argument("--fetch", nargs="?", const=DEFAULT, metavar="MODEL",
                        help=f"Download a model's files (default {DEFAULT}) and embed one text with it")
    parser.add_argument("--to", metavar="DIRECTORY", default=os.environ.get("FASTEMBED_CACHE_PATH"),
                        help="Where the files are kept (default FASTEMBED_CACHE_PATH, or ~/.cache/ihub-fastembed)")
    args = parser.parse_args(argv)
    if args.fetch:
        embedder = FastEmbedder(_resolve(args.fetch), cache_dir=args.to or None)
        made = embedder.embed(["A text to see that the model answers"])
        print(f"{embedder.model}: {len(made.vectors[0])} numbers a text, kept in {embedder.cache_dir}")
        return
    from fastembed import TextEmbedding
    print(f"{'model':<58}{'numbers':>8}{'GB':>7}")
    for entry in sorted(TextEmbedding.list_supported_models(), key=lambda e: e["size_in_GB"]):
        print(f"{entry['model']:<58}{entry['dim']:>8}{entry['size_in_GB']:>7.2f}")


if __name__ == "__main__":
    main()
