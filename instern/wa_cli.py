"""Talk to the WhatsApp Cloud API by hand, using the values in .env.

    uv run python -m instern.wa_cli check
    uv run python -m instern.wa_cli text 852XXXXXXXX "Hello from instern"
    uv run python -m instern.wa_cli template 852XXXXXXXX jaspers_market_order_confirmation_v1 \
        --lang en_US -p "John Doe" -p 123456 -p "Nov 25, 2026"
"""

from __future__ import annotations

import argparse
import json
import logging
import sys

from .messaging import WhatsAppCloudChannel, WhatsAppError


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="WhatsApp Cloud API test sender")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="read-only: confirm the token and phone number ID work")
    text = sub.add_parser("text", help="free-form message (only inside the 24-hour window)")
    text.add_argument("to")
    text.add_argument("body")
    tpl = sub.add_parser("template", help="approved template message")
    tpl.add_argument("to")
    tpl.add_argument("name")
    tpl.add_argument("--lang", default=None, help="template language code, e.g. en_US")
    tpl.add_argument("-p", "--param", action="append", default=[], help="body parameter, in order")
    args = parser.parse_args()

    try:
        channel = WhatsAppCloudChannel()
        if args.cmd == "check":
            print(json.dumps(channel.phone_number_info(), indent=2))
        elif args.cmd == "text":
            print(channel.send_text(args.to, args.body))
        else:
            print(channel.send_template(args.to, args.name, args.param, lang=args.lang))
    except WhatsAppError as err:
        print(err, file=sys.stderr)
        sys.exit(1)
    except RuntimeError as err:
        print(err, file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
