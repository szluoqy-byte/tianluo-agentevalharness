"""Run invokes this final scorer with the absolute path to eval-context.json."""
import json
import sys
from pathlib import Path


def main(context_path: Path) -> None:
    context = json.loads(context_path.read_bytes())
    output = Path(context["output_dir"])

    def write(data):
        (output / "reward.json").write_text(
            json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
        )

    path = context.get("response_path")
    if not path or not Path(path).is_file():
        write({"insufficient": "回复文件缺失"})
        return

    text = json.loads(Path(path).read_bytes())["text"]
    passed = isinstance(text, str) and text.strip() == "42"
    write({
        "reward": int(passed),
        "verdict": "pass" if passed else "fail",
        "reason": "回复为 42" if passed else "去除首尾空白后，回复未严格匹配 42",
        "judge_metrics": {"decimal_only": int(isinstance(text, str) and text.strip().isdecimal())},
        "evidence": ["target/response.json"],
    })


if __name__ == "__main__":
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    main(Path(sys.argv[1]))
