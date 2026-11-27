"""Developer commands: python -m skynet.cli seed"""

import argparse

from skynet import db, store


def main() -> None:
    parser = argparse.ArgumentParser(prog="skynet")
    parser.add_argument("command", choices=["seed", "reset"])
    parser.add_argument("--db", default="skynet.db")
    args = parser.parse_args()

    conn = db.connect(args.db)
    try:
        # Both names reload the fixtures from scratch.
        store.seed(conn)
    finally:
        conn.close()
    print(f"{args.command}: fixtures loaded into {args.db}")


if __name__ == "__main__":
    main()
