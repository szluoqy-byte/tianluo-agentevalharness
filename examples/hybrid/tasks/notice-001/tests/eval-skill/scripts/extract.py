"""Extract verifiable facts about the archived SMS. The Judge assigns the score."""

import json
import re
import sys
from pathlib import Path


def extract(context):
    artifacts = Path(context["artifacts_path"])
    index_path = Path(context["evidence_index_path"])
    if not index_path.is_file():
        return {"insufficient": "交付物归档索引缺失"}
    index = json.loads(index_path.read_bytes())
    if not artifacts.is_dir() or not index["ready"]:
        return {"insufficient": "交付物目录缺失或归档未完成"}
    for entry in index["unavailable"]:
        if entry["item"] == "notice.txt":
            return {"insufficient": f"notice.txt 未归档，{entry['reason']}"}

    path = artifacts / "notice.txt"
    if not path.is_file():
        return {"checks": {"file": False}}
    try:
        text = path.read_text(encoding="utf-8-sig").strip()
    except UnicodeDecodeError:
        return {"checks": {"file": True, "utf8": False}}

    return {
        "checks": {
            "file": True,
            "utf8": True,
            "length": 1 <= len(text) <= 80,
            "order_id": bool(re.search(r"(?<![A-Za-z0-9])A102(?![A-Za-z0-9])", text)),
            "old_time": bool(re.search(r"(?<!\d)14:00(?!\d)", text)),
            "new_time": bool(re.search(r"(?<!\d)16:00(?!\d)", text)),
        },
        "length": len(text),
        "text": text if len(text) <= 80 else None,
    }


def main(context_path):
    context = json.loads(context_path.read_bytes())
    result = extract(context)
    if "insufficient" in result:
        print(json.dumps({**result, "mode": context["mode"]}, ensure_ascii=False))
        return
    report = json.dumps(result, ensure_ascii=False)
    output = Path(context["output_dir"]) / "notice-checks.json"
    output.write_text(report + "\n", encoding="utf-8", newline="\n")
    print(report)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    main(Path(sys.argv[1]))
