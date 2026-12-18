"""Zugriff auf den Systempflege-Dienst."""
import aiohttp


class ApiError(Exception):
    pass


class AuthError(ApiError):
    pass


class Client:
    def __init__(self, session: aiohttp.ClientSession, url: str, token: str) -> None:
        self.session = session
        self.url = url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {token}"}

    async def _call(self, method: str, path: str, body=None):
        try:
            async with self.session.request(method, self.url + path, json=body, headers=self.headers,
                                            timeout=aiohttp.ClientTimeout(total=20)) as resp:
                data = await resp.json(content_type=None)
                if resp.status == 401:
                    raise AuthError("Token abgelehnt")
                if resp.status >= 400:
                    raise ApiError((data or {}).get("error", f"HTTP {resp.status}"))
                return data
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise ApiError(f"Dienst nicht erreichbar: {err}") from err

    async def state(self):
        return await self._call("GET", "/api/state")

    async def post(self, path: str, body=None):
        return await self._call("POST", path, body or {})
