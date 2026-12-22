# If you find any bugs, please let us know in the channel updates.
# You can 'git pull' to stay updated with the latest changes.

from sources.base.scraper import Scraper
import json
from bs4 import BeautifulSoup
from urllib.parse import urlparse, urljoin, quote, quote_plus
import re
from loguru import logger
from sources.base.utils import DEAULT_MSG_FORMAT
class ManhuaFastWebs(Scraper):
  def __init__(self):
    super().__init__()
    self.url = "https://manhuafast.net/"
    self.bg = None
    self.sf = "mufa"
    self.headers = {
      "Connection": "keep-alive",
      "Host":"manhuafast.net",
      "Referer": "https://manhuafast.net/",
      "sec-ch-ua": '"Google Chrome";v="137", "Chromium";v="137", "Not/A)Brand";v="24"',
      "sec-ch-ua-mobile": "?0",
      "sec-ch-ua-platform": "Windows",
      "Sec-Fetch-Dest": "empty",
      "Sec-Fetch-Mode": "cors",
      "Sec-Fetch-Site": "same-origin",
      "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
    }
  async def search(self, query: str = ""):
    url = f"https://manhuafast.net/?s={quote_plus(query)}&post_type=wp-manga&post_type=wp-manga"
    try:
      mangas = await self.get(url, headers=self.headers)
    except:
      try: mangas = await self.get(url, cs=True, headers=self.headers)
      except: return []
    bs = BeautifulSoup(mangas, "html.parser")
    con = bs.find(class_="tab-content-wrap")
    if not con:
      return []
    cards = con.find_all("div", class_="row c-tabs-item__content")
    results = []
    for card in cards:
      try:
        link = card.find("a")
        href = (link.get('href') or '').strip() if link else ''
        heading = card.find('h3')
        title = heading.text.strip() if heading else ''
        if not href or not title:
          continue
        img = card.find("img")
        poster = ((img.get('data-src') or img.get('src') or '').strip() if img else '')
        results.append({'url': href, 'poster': poster, 'title': title})
      except Exception:
        continue
    return results
  async def get_chapters(self, data, page: int=1):
    results = data
    content = await self.get(results['url'], headers=self.headers)
    if content:
      bs = BeautifulSoup(content, "html.parser")
      con = bs.find(class_="summary_content_wrap")
      generes = con.find_next(class_="genres-content") if con else None
      generes = ", ".join([g.text.strip() for g in generes.find_all("a")]) if generes else "N/A"
      des = bs.find(class_="summary__content show-more").text.strip() if bs.find(class_="summary__content show-more") else "N/A"
      results['msg'] = DEAULT_MSG_FORMAT.format(
        title=results['title'],
        status="N/A",
        genres=generes,
        summary=des[:200],
        url=results['url']
      )
    try:
      chapters_html = await self.post(f"{results['url']}ajax/chapters/", headers=self.headers)
    except:
      try: chapters_html = await self.post(f"{results['url']}ajax/chapters/", cs=True, headers=self.headers)
      except: chapters_html = None
    chapters_list = []
    if chapters_html:
      bs = BeautifulSoup(chapters_html, "html.parser")
      for card in bs.find_all("a"):
        link = card.get("href", "")
        if link and link.startswith("https://manhuafast.net/manga"):
          chapters_list.append({
            "title": card.text.strip(),
            "url": link
          })
    results['chapters'] = chapters_list
    return results
  def iter_chapters(self, data, page: int=1):
    chapters_list = []
    if not data or 'chapters' not in data:
      return []
    for card in data['chapters']:
      if isinstance(card, str):
        try:
          bs = BeautifulSoup(data['chapters'], "html.parser")
          for a_tag in bs.find_all("a"):
            link = a_tag.get("href", "")
            if link and link.startswith("https://manhuafast.net/manga"):
              chapters_list.append({
                "title": a_tag.text.strip(),
                "url": link,
                "manga_title": data['title'],
                "poster": data.get('poster'),
              })
        except:
          pass
        break
      else:
        chapters_list.append({
          "title": card.get("title", ""),
          "url": card.get("url", ""),
          "manga_title": data['title'],
          "poster": data.get('poster'),
        })
    return chapters_list[(page - 1) * 60:page * 60] if page != 1 else chapters_list
  async def get_pictures(self, url, data=None):
    response = await self.get(url, headers=self.headers)
    if not response:
      return []
    bs = BeautifulSoup(response, "html.parser")
    div_tags = bs.find(class_="reading-content")
    if not div_tags:
      return []
    image_links = []
    for img in div_tags.find_all(class_="page-break no-gaps"):
      candidate = img if img.name == "img" else (img.find('img') or img.find_next('img'))
      if candidate is None:
        continue
      image_url = (candidate.get('data-src') or candidate.get('src') or '').strip()
      image_url = image_url.replace('https:///', 'https://')
      if image_url:
        image_links.append(image_url)
    return image_links
  async def get_updates(self, page:int=1):
    output = []
    while page < 5:
      url = f"https://manhuafast.net/page/{page}/"
      results = await self.get(url, headers=self.headers)
      bs = BeautifulSoup(results, "html.parser")
      container = bs.find(class_="c-blog-listing c-page__content manga_content")
      container = container.find(class_="c-blog__content")
      mangas = container.find_all(class_="page-listing-item")
      if mangas:
        for manga in mangas:
          if manga:
            cards = manga.find_all(class_="col-6 col-md-3 badge-pos-1")
            if cards:
              for card in cards:
                try:
                  data = {}
                  a_tag = card.find_next("h3", {"class": "h5"}).find_next("a")
                  data['url'] = a_tag.get("href")
                  data['manga_title'] = a_tag.text.strip()
                  span_tag = card.find_next("span", {"class": "chapter font-meta"}).find_next("a")
                  data['chapter_url'] = span_tag.get("href")
                  data['title'] = span_tag.text.strip()
                  output.append(data)
                except:
                  continue
      page += 1
    return output
