API = "/api/v1"


def bearer(account):
    return {"Authorization": f"Bearer {account['key']}"}
