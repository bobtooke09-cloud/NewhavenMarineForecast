#!/usr/bin/env python3
"""Diagnostic: read seven Met Office Newhaven days with a real browser.
Does not change or publish the existing forecast dashboard.
"""
import asyncio
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from playwright.async_api import async_playwright

BASE = 'https://weather.metoffice.gov.uk/forecast/u100chk9u'
OUT = Path(__file__).resolve().parent

async def main():
    results = []
    today = datetime.now(ZoneInfo('Europe/London')).date()
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={'width': 1400, 'height': 900}, locale='en-GB', timezone_id='Europe/London')
        for offset in range(7):
            day = (today + timedelta(days=offset)).isoformat()
            url = f'{BASE}#?date={day}'
            entry = {'date': day, 'url': url}
            try:
                await page.goto(url, wait_until='domcontentloaded', timeout=45000)
                try:
                    await page.get_by_text('Tides', exact=True).first.wait_for(timeout=12000)
                except Exception:
                    pass
                await page.wait_for_timeout(2500)
                body = await page.locator('body').inner_text(timeout=15000)
                # Find tide section and stop at explanatory text / next section.
                match = re.search(r'(?im)^Tides\s*$', body)
                section = body[match.end():match.end()+1800] if match else ''
                for boundary in ('Tide information is from', 'Tide times explained', '\nSea\n'):
                    if boundary in section:
                        section = section.split(boundary, 1)[0]
                tide_pattern = re.compile(r'(?i)(HIGH|LOW)\s*TIDE\s*(\d{1,2}:\d{2}\s*(?:am|pm))\s*(\d+(?:\.\d+)?)\s*metres?')
                entry['tides'] = [{'type': kind.lower(), 'time': time.strip(), 'height_m_cd': float(height)} for kind,time,height in tide_pattern.findall(section)]
                entry['tide_text'] = section[:1200]
                entry['sea_text'] = (body[body.find('\nSea\n'):body.find('\nSea\n')+650] if '\nSea\n' in body else '')
                entry['page_title'] = await page.title()
                entry['body_excerpt'] = body[:450]
                print(f"{day}: {len(entry['tides'])} tides", flush=True)
            except Exception as exc:
                entry['error'] = str(exc)
                print(f'{day}: {exc}', flush=True)
            results.append(entry)
        await browser.close()
    signatures = [json.dumps(x.get('tides', []), sort_keys=True) for x in results]
    distinct = len(set(signatures))
    report = {
        'purpose': 'Playwright diagnostic, not validated production forecast',
        'generated_utc': datetime.now(ZoneInfo('UTC')).isoformat(),
        'distinct_tide_tables': distinct,
        'all_seven_have_tides': all(len(x.get('tides', [])) >= 2 for x in results),
        'seven_distinct_tables': distinct == 7,
        'days': results,
    }
    (OUT/'tide_probe_report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print('Report written: tide_probe_report.json')
    print('Seven distinct tide tables:', report['seven_distinct_tables'])

if __name__ == '__main__':
    asyncio.run(main())
