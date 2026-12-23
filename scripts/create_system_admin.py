"""Create the System Administrator account, which registers shops and runs backups.

Run from the FYP-Backend folder:
    .venv\\Scripts\\python scripts\\create_system_admin.py --email admin@example.com --name "Your Name"

It asks for the password (hidden). The account belongs to no shop.
"""

import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import func, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.database import engine  # noqa: E402
from app.models import User, UserRole  # noqa: E402
from app.security import hash_password  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="Create a system administrator.")
    parser.add_argument("--email", required=True)
    parser.add_argument("--name", required=True)
    args = parser.parse_args()
    password = getpass.getpass("Password (at least 8 characters, hidden): ")
    if len(password) < 8 or password != getpass.getpass("Repeat it: "):
        sys.exit("The passwords are too short or do not match. Nothing was changed.")
    with Session(engine) as db:
        if db.scalar(select(User.id).where(func.lower(User.email) == args.email.lower())):
            sys.exit("An account with this email already exists. Nothing was changed.")
        db.add(User(full_name=args.name, email=args.email, password_hash=hash_password(password),
                    role=UserRole.SYSTEM_ADMIN))
        db.commit()
    print(f"Created the system administrator {args.email}.")


if __name__ == "__main__":
    main()
