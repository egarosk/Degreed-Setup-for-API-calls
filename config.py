# config.py

import os
from dotenv import load_dotenv

load_dotenv()

ENVIRONMENTS = {
    "betatest": {
        "CLIENT_ID": os.getenv("BETATEST_CLIENT_ID"),
        "CLIENT_SECRET": os.getenv("BETATEST_CLIENT_SECRET"),
        "TOKEN_URL": os.getenv("BETATEST_TOKEN_URL"),
        "API_BASE_URL": "https://api.betatest.degreed.com/api/v2",
    },
    "prod": {
        "CLIENT_ID": os.getenv("PROD_CLIENT_ID"),
        "CLIENT_SECRET": os.getenv("PROD_CLIENT_SECRET"),
        "TOKEN_URL": os.getenv("PROD_TOKEN_URL"),
        "API_BASE_URL": "https://api.degreed.com/api/v2",
    },
}

def get_env_config(env_name: str):
    env_name = env_name.lower()
    if env_name not in ENVIRONMENTS:
        raise ValueError(f"Unknown environment '{env_name}'. Choose 'betatest' or 'prod'.")
    return ENVIRONMENTS[env_name]
