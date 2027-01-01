import argparse
import getpass
import logging
import sys

import uvicorn

from dbchat.api.app import create_app
from dbchat.api.auth import hash_password
from dbchat.config import ConfigError


def main() -> None:
    parser = argparse.ArgumentParser(prog="dbchat", description="Start the chatbot API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--hash-password", action="store_true", help="ask for a password, print its hash and stop"
    )
    options = parser.parse_args()
    if options.hash_password:
        password = getpass.getpass("Password: ")
        if len(password) < 12 or password != getpass.getpass("Again: "):
            sys.exit("The passwords differ or have fewer than 12 characters.")
        print(hash_password(password))
        return
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        app = create_app()
    except ConfigError as error:
        sys.exit(f"Configuration error: {error}")
    uvicorn.run(app, host=options.host, port=options.port)


if __name__ == "__main__":
    main()
