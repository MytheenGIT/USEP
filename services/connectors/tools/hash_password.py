"""Print the admin password hash to put in INGESTION_ADMIN_PASSWORD_HASH. The password is read without echo."""

import getpass

from console_api.auth import hash_password

if __name__ == "__main__":
    print(hash_password(getpass.getpass("Admin password: ")))
