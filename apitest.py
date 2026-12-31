#!/usr/bin/env python3
"""Met Office Newhaven seven-day extraction feasibility test.

Run using the existing GitHub Actions workflow. Writes a diagnostic JSON file,
not a live forecast: date selection and completeness must be proved first.
"""
import json
import re
import hashlib
from datetime import datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

BASE = 'https://weather.metoffice.gov.uk/forecast/u100chk9u'
OUT = Path(__file__).resolve().parent / 'tide_probe_report.json'

class VisibleText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ignore = 0
        self.parts = []
    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.ignore += 1
    def handle_endtag(self, tag):
        if tag in ('script', 'style'):
            self.ignore = max(0, self.ignore - 1)
    def handle_data(self, text):
        if not self.ignore:
            text = ' '.join(text.split())
            if text:
                self.parts.append(text)

def retrieve(url):
    request = Request(url, headers={
        'User-Agent': 'Mozilla/5.0 (compatible; NewhavenMarineForecast/0.2; personal test)',
        'Accept': 'text/html',
    })
    with urlopen(request, timeout=30) as response:
        return response.read(5_000_000).decode('utf-8', errors='replace')

def inspect(day, html):
    parser = VisibleText()
    parser.feed(html)
    text = '\n'.join(parser.parts)
    # Restrict tide matching to the first actual tide display, not CSS or unrelated text.
    match = re.search(r'(?im)^Tides$', text)
    section = text[match.end():match.end() + 1500] if match else ''
    if 'Tide information is from' in section:
        section = section.split('Tide information is from', 1)[0]
    pattern = re.compile(r'(?im)^(high|low) tide\s*\n(\d{1,2}:\d{2}\s*(?:am|pm))\s*\n(\d+(?:\.\d+)?)\s*metres?')
    events = [{'type': kind.lower(), 'time': time.strip(), 'height_m_cd': float(height)}
              for kind, time, height in pattern.findall(section)]
    return {
        'requested_date': day,
        'html_sha256': hashlib.sha256(html.encode()).hexdigest(),
        'html_length': len(html),
        'tides': events,
        'tide_section_preview': section[:650],
        'weather_table_present': 'Wind speed and direction' in text,
        'wave_section_present': 'Highest wave' in text,
        'weather_text_preview': text[:600],
    }

def main():
    today = datetime.now(ZoneInfo('Europe/London')).date()
    results = []
    for i in range(7):
        day = (today + timedelta(days=i)).isoformat()
        # The site's visible date selector uses a URL fragment (#?date=...),
        # which is NOT sent to the server. Test a real query parameter instead.
        url = BASE + '?' + urlencode({'date': day})
        try:
            html = retrieve(url)
            result = inspect(day, html)
            result['url'] = url
            results.append(result)
            print(f"{day}: {len(result['tides'])} tide events, HTML {result['html_length']} bytes")
        except Exception as exc:
            results.append({'requested_date': day, 'error': str(exc)})
            print(f'{day}: retrieval failed: {exc}')
    signatures = [json.dumps(r.get('tides', []), sort_keys=True) for r in results if 'tides' in r]
    distinct = len(set(signatures))
    report = {
        'purpose': 'DIAGNOSTIC ONLY - not a validated seven-day forecast',
        'generated_utc': datetime.now(ZoneInfo('UTC')).isoformat(),
        'source': BASE,
        'distinct_tide_tables': distinct,
        'date_specific_tides_verified': len(signatures) == 7 and distinct == 7 and all(len(r.get('tides', [])) >= 2 for r in results),
        'note': 'The #?date= fragment used by the Met Office UI never reaches the server. A ?date= query may also be ignored. Do not publish tide events as belonging to the requested date unless verified.',
        'days': results,
    }
    OUT.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print('Saved tide_probe_report.json')
    print('Date-specific tide data verified:', report['date_specific_tides_verified'])
    if not report['date_specific_tides_verified']:
        print('STOP: no replacement of existing dashboard data; inspect report to identify the true data endpoint.')

if __name__ == '__main__':
    main()
