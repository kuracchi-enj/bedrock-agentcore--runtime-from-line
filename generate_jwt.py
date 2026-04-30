import json
import os
import time

import jwt
from dotenv import load_dotenv
from jwt.algorithms import RSAAlgorithm


load_dotenv()

LINE_CHANNEL_ID = os.environ["LINE_CHANNEL_ID"]
LINE_ASSERTION_SIGNING_KEY_ID = os.environ["LINE_ASSERTION_SIGNING_KEY_ID"]
LINE_PRIVATE_KEY_JWK = os.environ["LINE_PRIVATE_KEY_JWK"]


def build_jwt() -> str:
    headers = {
        "alg": "RS256",
        "typ": "JWT",
        "kid": LINE_ASSERTION_SIGNING_KEY_ID,
    }

    payload = {
        "iss": LINE_CHANNEL_ID,
        "sub": LINE_CHANNEL_ID,
        "aud": "https://api.line.me/",
        "exp": int(time.time()) + (60 * 30),
        "token_exp": 60 * 60 * 24 * 30,
    }

    private_key = json.loads(LINE_PRIVATE_KEY_JWK)
    key = RSAAlgorithm.from_jwk(json.dumps(private_key))

    return jwt.encode(payload, key, algorithm="RS256", headers=headers)


if __name__ == "__main__":
    print(build_jwt())
