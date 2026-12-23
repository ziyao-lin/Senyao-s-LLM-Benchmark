from fastapi.testclient import TestClient

from backend.app.config import get_settings
from backend.app.security.access import OWNER


class OwnerTestClient(TestClient):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.auth = (OWNER, get_settings().benchmark_admin_password)
