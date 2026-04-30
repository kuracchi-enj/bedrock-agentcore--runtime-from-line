import sys

from strands_agent.agent import create_agent, extract_text


def main() -> int:
    prompt = sys.stdin.read().strip()
    if not prompt:
        print("stdin is empty", file=sys.stderr)
        return 1

    agent = create_agent()
    response = agent(prompt)
    print(extract_text(response))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
