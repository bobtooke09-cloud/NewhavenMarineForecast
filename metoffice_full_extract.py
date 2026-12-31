"""Newhaven Met Office seven-day diagnostic. Requires playwright Chromium."""
import asyncio,json,re,sys
from datetime import datetime,timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from playwright.async_api import async_playwright
BASE='https://weather.metoffice.gov.uk/forecast/u100chk9u'
HEADINGS=['Tides','Sea','Wind','Feels like','Next rain','Humidity','UV','Visibility','Sunrise and sunset','Air pollution']
def number(text,label,unit=''):
 m=re.search(re.escape(label)+r'\s*(-?\d+(?:\.\d+)?)\s*'+re.escape(unit),text,re.I)
 return float(m.group(1)) if m else None
def date_header(text,day):
 d=datetime.fromisoformat(day)
 label=d.strftime('%A')+' '+str(d.day)+' '+d.strftime('%B')
 # The site uses 'Today' for the current date.
 if d.date()==datetime.now(ZoneInfo('Europe/London')).date(): label='Today'
 return re.search(r'(?im)^\s*'+re.escape(label)+r'\s*\n\s*\|\s*\n\s*Newhaven\s*-\s*West Quay',text)
def weather(text,day):
 weekday=datetime.fromisoformat(day).strftime('%A')
 lines=[x.strip() for x in text.split('Hourly forecast',1)[0].splitlines() if x.strip()]
 starts=[i for i,x in enumerate(lines) if x.lower() in (weekday.lower(),'today')]
 for i in starts:
  temp=None;condition=None
  for line in lines[i+1:i+15]:
   m=re.fullmatch(r'(-?\d+(?:\.\d+)?)\s*°\s*C?',line)
   if m and temp is None:temp=float(m.group(1))
   if re.search(r'(?i)\b(sunny|clear|cloudy|overcast|rain|showers|drizzle|snow|sleet|fog|mist|thunder|sunshine|bright|hazy)\b',line) and not re.search(r'(?i)degrees celsius|forecast|chance of|\d+%',line):condition=line
   if temp is not None and condition:return {'day':weekday,'temperature_c':temp,'condition':condition}
 return {'day':weekday,'temperature_c':None,'condition':None,'diagnostic_hero_tail':lines[-100:]}
def parse(text,day):
 header=date_header(text,day)
 if not header:raise ValueError('Requested date heading not present above summary')
 # Extract only the summary following the verified date heading.
 block=text[header.end():]
 stop=re.search(r'(?m)^\s*(?:Forecast filters \(\d+\)|Time and weather)\s*$',block)
 if stop:block=block[:stop.start()]
 panels={}
 for i,name in enumerate(HEADINGS):
  m=re.search(r'(?m)^\s*'+re.escape(name)+r'\s*$',block)
  if not m:panels[name]='';continue
  end=len(block)
  for later in HEADINGS[i+1:]:
   n=re.search(r'(?m)^\s*'+re.escape(later)+r'\s*$',block[m.end():])
   if n:end=min(end,m.end()+n.start())
  panels[name]=block[m.end():end].strip()
 tides=[{'type':k.lower(),'time':t.replace(' ',''),'height_m_cd':float(h)} for k,t,h in re.findall(r'\b(HIGH|LOW) TIDE\s+(\d{1,2}:\d{2}\s*[ap]m)\s+(\d+(?:\.\d+)?)\s*metres',panels['Tides'],re.I)]
 rain=panels['Next rain'];chance=number(rain,'CHANCE OF RAIN','%')
 if chance is None:
  m=re.search(r'(?i)\b(?:rain|showers|drizzle|snow|sleet)\s*(<\s*\d+|\d+(?:\.\d+)?)\s*%',rain)
  if m:
   value=m.group(1).replace(' ','');chance={'less_than_percent':float(value[1:])} if value.startswith('<') else float(value)
 times=re.findall(r'\b\d{2}:\d{2}\b',panels['Sunrise and sunset'])
 updated=re.search(r'Updated:\s*([^\n]+)',text)
 result={'date':day,'url':f'{BASE}#?date={day}','verified_date_header':header.group(0).strip(),'daily_weather':weather(text[:header.start()],day),'updated_text':updated.group(1) if updated else None,'tides':tides,'wave_high_m':number(panels['Sea'],'HIGHEST WAVE','m'),'wave_low_m':number(panels['Sea'],'LOWEST WAVE','m'),'wind_gust_max_mph':number(panels['Wind'],'DAILY HIGHEST GUST','mph'),'feels_like_c':{'high':number(panels['Feels like'],'DAILY HIGH','°C'),'low':number(panels['Feels like'],'DAILY LOW','°C')},'rain_chance_percent':chance,'humidity_percent':{'high':number(panels['Humidity'],'DAILY HIGH','%'),'low':number(panels['Humidity'],'DAILY LOW','%')},'sunrise':times[0] if times else None,'sunset':times[1] if len(times)>1 else None,'panels_raw':panels}
 errors=[]
 if len(tides)<3:errors.append('Missing tides')
 if result['wave_high_m'] is None or result['wave_low_m'] is None:errors.append('Missing waves')
 if result['wind_gust_max_mph'] is None:errors.append('Missing gust')
 if result['daily_weather']['condition'] is None:errors.append('Missing weather hero')
 result['validation_errors']=errors
 return result
async def main():
 today=datetime.now(ZoneInfo('Europe/London')).date();days=[]
 async with async_playwright() as p:
  browser=await p.chromium.launch(headless=True)
  context=await browser.new_context(locale='en-GB',timezone_id='Europe/London',viewport={'width':1440,'height':1000})
  for offset in range(7):
   day=(today+timedelta(days=offset)).isoformat();url=f'{BASE}#?date={day}';page=await context.new_page()
   try:
    await page.goto(url,wait_until='domcontentloaded',timeout=60000)
    # Poll for the requested DATE next to the summary, not merely any tides.
    for attempt in range(45):
     text=await page.locator('body').inner_text()
     h=date_header(text,day)
     if h and re.search(r'(?m)^\s*Tides\s*$',text[h.end():]) and re.search(r'(?m)^\s*Sea\s*$',text[h.end():]):break
     await page.wait_for_timeout(1000)
    else:raise TimeoutError('Requested date never appeared in summary heading')
    await page.wait_for_timeout(1000)
    item=parse(await page.locator('body').inner_text(),day)
   except Exception as e:item={'date':day,'url':url,'validation_errors':[f'{type(e).__name__}: {e}']}
   print(day,item['validation_errors'],flush=True);days.append(item);await page.close()
  await browser.close()
 report={'purpose':'Diagnostic candidate, not published forecast','generated_utc':datetime.now(ZoneInfo('UTC')).isoformat(),'source':BASE,'days':days,'complete_daily_summaries':len(days)==7 and all(not x['validation_errors'] for x in days)}
 Path('forecast_candidate.json').write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding='utf-8')
 return 0 if report['complete_daily_summaries'] else 1
if __name__=='__main__':sys.exit(asyncio.run(main()))
