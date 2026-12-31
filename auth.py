from config import get_env_config
import requests

class TokenManager:
    _instances = {}  # one instance per environment

    def __new__(cls, environment="betatest"):
        if environment not in cls._instances:
            cls._instances[environment] = super(TokenManager, cls).__new__(cls)
        return cls._instances[environment]

    def __init__(self, environment="betatest"):
        if hasattr(self, "_initialised"):
            return

        self.environment = environment
        cfg = get_env_config(environment)

        self.client_id = cfg["CLIENT_ID"]
        self.client_secret = cfg["CLIENT_SECRET"]
        self.token_url = cfg["TOKEN_URL"]
        self.access_token = None

        self.refresh_access_token()
        self._initialised = True

    def refresh_access_token(self):
        payload = {
            "grant_type": "client_credentials",
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "scope": "content:read,skill_plans:read,skill_plans:write,pathways:read,pathways:write,users:read,groups:read,groups:write,skill:read"
        }

        headers = {"content-type": "application/x-www-form-urlencoded"}
        response = requests.post(self.token_url, data=payload, headers=headers, timeout=30)
        response.raise_for_status()

        self.access_token = response.json()["access_token"]

    def get_access_token(self):
        return self.access_token