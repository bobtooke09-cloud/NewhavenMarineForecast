#!/usr/bin/env python3
"""Diagnostic probe for publicly displayed Newhaven Met Office tide data.

This does not bypass access controls. It checks whether the public HTML response
contains a seven-day tide table and saves a local diagnostic report. No forecast
JSON is published unless seven days are actually extracted.
"""
import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from html.parser import HTMLParser

URL = 'https://weather.metoffice.gov.uk/forecast/u100chk9u'
OUT = Path(__file__).resolve().parent

class TextParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
    def handle_data(self, data):
        text = ' '.join(data.split())
        if text:
            self.parts.append(text)

def main():
    req = Request(URL, headers={'User-Agent': 'NewhavenMarineForecast/0.1 (personal research; GitHub Pages)', 'Accept': 'text/html'})
    try:
        with urlopen(req, timeout=25) as response:
            html = response.read(4_000_000).decode('utf-8', 'replace')
    except (HTTPError, URLError, TimeoutError) as exc:
        print(f'Unable to retrieve page: {exc}', file=sys.stderr)
        return 1
    parser = TextParser()
    parser.feed(html)
    text = '\n'.join(parser.parts)
    # Save evidence for inspection, without claiming the whole page is tide data.
    matches = list(re.finditer(r'(?i)\btides?\b', text))
    excerpts = [text[max(0, m.start()-120):m.end()+700] for m in matches[:15]]
    report = {'url': URL, 'retrieved_utc': __import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat(),
              'html_length': len(html), 'tide_mentions': len(matches), 'excerpts': excerpts}
    (OUT / 'tide_probe_report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    # Avoid falsely attributing unrelated numbers or a single day's tide table to seven days.
    print(f"Retrieved HTML ({len(html)} characters); found {len(matches)} mentions of 'tide'.")
    print('Diagnostic saved: tide_probe_report.json')
    print('Seven-day extraction is NOT yet verified. Existing dashboard remains unchanged.')
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
