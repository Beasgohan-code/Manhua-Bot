# If you find any bugs, please let us know in the channel updates.
# You can 'git pull' to stay updated with the latest changes.

import asyncio

import requests
from cloudscraper import create_scraper
from asyncio import to_thread
class Scraper:
  _shared_scraper = None
  _shared_session = None
  def __init__(self):
    if Scraper._shared_scraper is None:
      Scraper._shared_scraper = create_scraper()
    if Scraper._shared_session is None:
      Scraper._shared_session = requests.Session()
      Scraper._shared_session.headers.update({
          'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
      })
    self.scraper = Scraper._shared_scraper
    self.session = Scraper._shared_session
  def close(self):
    pass
  async def _call(self, method, url, rjson, cs, args, kwargs):
      # One retry for answers that fail fast (refused connection, hiccuping
      # gateway). A slow answer is not retried: the caller sets the timeout
      # budget, and doubling a 30s wait helps nobody.
      sender = self.scraper if cs else self.session
      func = getattr(sender, method)
      response = None
      for attempt in range(2):
        try:
          response = await to_thread(func, url, *args, **kwargs)
        except (requests.exceptions.ConnectionError, requests.exceptions.ChunkedEncodingError):
          if attempt:
            raise
          await asyncio.sleep(0.6)
          continue
        if response.status_code in (429, 502, 503, 504) and not attempt:
          await asyncio.sleep(0.6)
          continue
        break
      if response is not None and response.status_code == 200:
        if rjson:
          try:
            return response.json()
          except ValueError:
            return None  # an HTML challenge/error page is not JSON; None means no answer
        return response.text
      return None
  async def get(self, url, rjson=None, cs=None, timeout=30, *args, **kwargs):
      if 'timeout' not in kwargs:
          kwargs['timeout'] = timeout
      if not cs:
        kwargs.setdefault('headers', {})
      return await self._call('get', url, rjson, cs, args, kwargs)
  async def post(self, url, rjson=None, cs=None, timeout=30, *args, **kwargs):
    if 'timeout' not in kwargs:
        kwargs['timeout'] = timeout
    if not cs:
      kwargs.setdefault('headers', {})
    return await self._call('post', url, rjson, cs, args, kwargs)
