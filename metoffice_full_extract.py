#!/usr/bin/env python3
"""Newhaven Met Office seven-day browser extractor (review build).

Collects complete visible daily text, rendered tables, and structured key daily
metrics. Produces forecast_candidate.json as an Actions artifact only. It does
not update GitHub Pages. Respect the source's terms before scheduled reuse.
"""
import asyncio
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from playwright.async_api import async_playwright

BASE='https://weather.metoffice.gov.uk/forecast/u100chk9u'
OUT=Path(__file__).resolve().parent/'forecast_candidate.json'

def section(text, start, stops, maxlen=3500):
    m=re.search(r'(?im)^\s*'+re.escape(start)+r'\s*$',text)
    if not m:return ''
    chunk=text[m.end():m.end()+maxlen]
    for stop in stops:
        x=re.search(re.escape(stop),chunk,re.I)
        if x:chunk=chunk[:x.start()]
    return chunk

def one(pattern,text,cast=float):
    m=re.search(pattern,text,re.I)
    return cast(m.group(1)) if m else None

def time24(s):
    m=re.fullmatch(r'(\d{1,2}):(\d{2})\s*(am|pm)',s.strip(),re.I)
    if not m:return None
    h,minute=int(m[1]),int(m[2])
    if not 1<=h<=12 or minute>59:return None
    return f'{h%12+(12 if m[3].lower()=="pm" else 0):02d}:{minute:02d}'

def parse(day,text):
    tide=section(text,'Tides',['Tide information is from','Tide times explained'])
    sea=section(text,'Sea',['\nWind\n'])
    wind=section(text,'Wind',['\nFeels like\n'])
    feels=section(text,'Feels like',['\nNext rain\n'])
    rain=section(text,'Next rain',['\nHumidity\n'])
    tides=[]
    for typ,tm,h in re.findall(r'(HIGH|LOW)\s*TIDE\s*(\d{1,2}:\d{2}\s*(?:am|pm))\s*(\d+(?:\.\d+)?)\s*metres?',tide,re.I):
        t=time24(tm)
        if t:tides.append({'type':typ.lower(),'time_local':t,'height_m_chart_datum':float(h)})
    return {'date':day,'tides':tides,
        'wave_min_m':one(r'LOWEST\s+WAVE\s*(\d+(?:\.\d+)?)\s*m',sea),
        'wave_max_m':one(r'HIGHEST\s+WAVE\s*(\d+(?:\.\d+)?)\s*m',sea),
        'max_wind_gust_mph':one(r'DAILY\s+HIGHEST\s+GUST\s*(\d+)\s*mph',wind,int),
        'feels_like_min_c':one(r'DAILY\s+LOW\s*(-?\d+)\s*°\s*C',feels,int),
        'feels_like_max_c':one(r'DAILY\s+HIGH\s*(-?\d+)\s*°\s*C',feels,int),
        'rain_summary':rain.strip()[:350],
        'raw_sections':{'tides':tide.strip(),'sea':sea.strip(),'wind':wind.strip(),'feels_like':feels.strip()},
    }

async def main():
    today=datetime.now(ZoneInfo('Europe/London')).date()
    results=[]
    async with async_playwright() as p:
        browser=await p.chromium.launch(headless=True)
        page=await browser.new_page(viewport={'width':1440,'height':1000},locale='en-GB',timezone_id='Europe/London')
        for i in range(7):
            day=(today+timedelta(days=i)).isoformat()
            record={'date':day,'url':f'{BASE}#?date={day}'}
            try:
                await page.goto(record['url'],wait_until='domcontentloaded',timeout=45000)
                await page.get_by_text('Tides',exact=True).first.wait_for(timeout=15000)
                await page.wait_for_timeout(2500)
                body=await page.locator('body').inner_text(timeout=15000)
                record.update(parse(day,body))
                # Capture every rendered table and its row/cell text without assuming
                # the hourly forecast has the same layout as the daily cards.
                record['rendered_tables']=await page.locator('table').evaluate_all('''tables => tables.map(t => ({
                  caption: t.caption?.innerText || '',
                  headers: Array.from(t.querySelectorAll('thead th')).map(x=>x.innerText.trim()),
                  rows: Array.from(t.querySelectorAll('tr')).map(tr=>Array.from(tr.querySelectorAll('th,td')).map(c=>c.innerText.trim()))
                }))''')
                # Store all visible page data for inspection, including weather
                # conditions, temperatures, wind direction and hourly rows.
                record['rendered_text']=body
                record['validation_errors']=[]
                if len(record['tides'])<2:record['validation_errors'].append('Missing tide events')
                if record['wave_min_m'] is None or record['wave_max_m'] is None:record['validation_errors'].append('Missing wave range')
                print(f"{day}: tides={len(record['tides'])}, tables={len(record['rendered_tables'])}, issues={record['validation_errors']}",flush=True)
            except Exception as exc:
                record['validation_errors']=[str(exc)]
                print(f'{day}: {exc}',flush=True)
            results.append(record)
        await browser.close()
    result={'status':'REVIEW_ONLY_NOT_PUBLISHED','source':BASE,
        'generated_utc':datetime.now(ZoneInfo('UTC')).isoformat(),
        'timezone':'Europe/London','tide_datum':'Chart Datum',
        'daily':results,
        'daily_summary_complete':all(not x.get('validation_errors') for x in results),
        'note':'Full rendered text and HTML tables are captured for all seven dates. Detailed hourly wave data and air temperature must be mapped from verified records before dashboard use. Check terms before automated redistribution.'}
    OUT.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print('Saved forecast_candidate.json (review only; dashboard unchanged)')

if __name__=='__main__':asyncio.run(main())
