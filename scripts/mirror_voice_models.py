"""Copy voice models from their Hugging Face repos into a backup repo you own.

pos downloads each voice model from its own repo at a pinned commit, then tries
the mirrors in `pos.voice.MIRRORS`. This script fills such a mirror: for each
chosen model and size it downloads the file through pos's own downloader (so
the SHA-256 is checked), uploads it to <repo>/<model id>/<file name>, and
writes a README crediting each source and licence.

Only open-licence models are copied unless --allow-custom is given: read a
custom licence's terms before re-hosting it.

Run it yourself, signed in to your own account:

    uv run --with huggingface_hub hf auth login
    uv run --with huggingface_hub python scripts/mirror_voice_models.py --repo <you>/pos-voice-models

Then add "<you>/pos-voice-models" to MIRRORS in src/pos/voice/__init__.py.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

from pos import voice
from pos.voice import download

# The recommended set: one per hardware tier and role, open licences only.
DEFAULT_MODELS = [
    "cohere-transcribe-2.0-nano",
    "moonshine-streaming-tiny",
    "moonshine-streaming-small",
    "nemotron-3.5-asr-streaming-0.6b",
    "qwen3-asr-0.6b",
]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", required=True, help="your backup repo, e.g. you/pos-voice-models")
    ap.add_argument("--models", nargs="*", default=DEFAULT_MODELS, help="model ids (default: the recommended set)")
    ap.add_argument("--quant", action="append", help="sizes to copy (default: each model's default); repeatable")
    ap.add_argument("--allow-custom", action="store_true", help="also copy models under custom licences")
    ap.add_argument("--private", action="store_true", help="create the repo as private")
    ap.add_argument("--dry-run", action="store_true", help="list what would be copied, change nothing")
    args = ap.parse_args()

    plan = []
    for model_id in args.models:
        entry = voice._find(model_id)
        if entry is None:
            print(f"unknown model: {model_id}", file=sys.stderr)
            return 2
        if entry.get("license_custom") and not args.allow_custom:
            print(f"skip {entry['id']}: custom licence ({entry['license']}); read it, then use --allow-custom")
            continue
        for quant in args.quant or [entry["default_quant"]]:
            m = voice.resolve(entry, quant)
            if m["quant"] != quant.upper() and args.quant:
                print(f"skip {entry['id']} {quant}: no such size")
                continue
            plan.append(m)

    total = sum(m["size_bytes"] for m in plan)
    for m in plan:
        print(f"  {m['id']:36} {m['quant']:7} {m['size_bytes'] / 1e6:8.0f} MB  {m['license']}")
    print(f"{len(plan)} files, {total / 1e9:.2f} GB -> {args.repo}")
    if args.dry_run or not plan:
        return 0

    try:
        from huggingface_hub import HfApi
    except ImportError:
        print("needs huggingface_hub: run with `uv run --with huggingface_hub ...`", file=sys.stderr)
        return 2

    api = HfApi()
    api.create_repo(args.repo, repo_type="model", private=args.private, exist_ok=True)
    have = set(api.list_repo_files(args.repo))

    with tempfile.TemporaryDirectory(prefix="pos-mirror-") as tmp:
        voice.MODELS_DIR = Path(tmp)  # download into a scratch folder, not the user's models
        for m in plan:
            dest = f"{m['id']}/{m['file']}"
            if dest in have:
                print(f"have {dest}")
                continue
            print(f"get  {dest}")
            for event in download.download_model(m):  # checks size and SHA-256
                if event["status"] == "downloading":
                    print(f"\r     {event['percent']:5.1f}%", end="", flush=True)
            print()
            path = download.model_file_path(m)
            api.upload_file(path_or_fileobj=str(path), path_in_repo=dest, repo_id=args.repo,
                            commit_message=f"Add {dest}")
            path.unlink()
            print(f"put  {dest}")

    api.upload_file(path_or_fileobj=_readme(plan, args.repo).encode(), path_in_repo="README.md",
                    repo_id=args.repo, commit_message="Update README")
    print(f"done: add \"{args.repo}\" to MIRRORS in src/pos/voice/__init__.py")
    return 0


def _readme(plan: list[dict], repo: str) -> str:
    rows = "\n".join(
        f"| {m['label']} | `{m['id']}/{m['file']}` | [{m['repo']}](https://huggingface.co/{m['repo']}/tree/{m['revision']}) "
        f"| {m['license']} | `{m['sha256']}` |"
        for m in plan
    )
    return f"""---
license: other
tags: [automatic-speech-recognition, gguf, transcribe.cpp]
---
# {repo.split('/')[-1]}

Backup copies of speech-to-text models used by [pos](https://github.com/Aakashjammula/pos-harness)'s voice
input. Each file is an unchanged copy of the GGUF published by its source repo, at the commit linked below;
the SHA-256 matches the source. Each model keeps its own licence, and all credit belongs to its authors.

| Model | File | Source | Licence | SHA-256 |
|---|---|---|---|---|
{rows}
"""


if __name__ == "__main__":
    raise SystemExit(main())
