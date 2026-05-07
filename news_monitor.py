import asyncio
import anthropic
import requests
import json
import os
import re
import sys
from playwright.async_api import async_playwright
from datetime import datetime

DISCORD_WEBHOOK = os.environ['DISCORD_WEBHOOK']
CLAUDE_API_KEY = os.environ['CLAUDE_API_KEY']

async def get_news():
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()
        await page.goto('https://www.saveticker.com/app/news', wait_until='networkidle')
        await page.wait_for_timeout(3000)
        text = await page.inner_text('body')
        await browser.close()
        return text

def parse_news(text):
    lines = [l.strip() for l in text.split('\n') if l.strip()]
    start_idx = next((i for i, l in enumerate(lines) if '전체' in l and '최신순' in l), 0)
    news_lines = lines[start_idx + 1:]
    sources = ['로이터', 'SAVE', '파이낸셜주스']
    categories = ['속보', '정보', '시황/분석', '분석', '암호화폐']
    time_pattern = re.compile(r'^\d+분 전$|^방금 전$|^\d+시간 전$|^\d{4}\.\s*\d{2}\.\s*\d{2}')
    news = []
    i = 0
    while i < len(news_lines):
        line = news_lines[i]
        if line in sources:
            item = {'source': line, 'category': '', 'time': '', 'title': ''}
            i += 1
            if i < len(news_lines) and news_lines[i] == '·': i += 1
            if i < len(news_lines) and news_lines[i] in categories:
                item['category'] = news_lines[i]; i += 1
            if i < len(news_lines) and time_pattern.match(news_lines[i]):
                item['time'] = news_lines[i]; i += 1
            if (i < len(news_lines) and news_lines[i] not in sources
                    and not time_pattern.match(news_lines[i]) and news_lines[i] != '·'):
                item['title'] = news_lines[i]; i += 1
            if i < len(news_lines) and news_lines[i].isdigit(): i += 1
            if item['title'] and item['title'] != '·': news.append(item)
        else:
            i += 1
    return news

def filter_news_with_claude(news_list):
    client = anthropic.Anthropic(api_key=CLAUDE_API_KEY)
    news_text = '\n'.join([f"{i+1}. [{n['source']}][{n['category']}][{n['time']}] {n['title']}" for i, n in enumerate(news_list)])
    response = client.messages.create(
        model='claude-haiku-4-5-20251001', max_tokens=3000,
        messages=[{'role': 'user', 'content': f"""당신은 증시 뉴스 분석 전문가입니다.

뉴스 목록:
{news_text}

1. "카더라" 포함 뉴스는 rumors로 분리
2. 나머지 중 중요도 상위 10개 선별 (🔴 전쟁/지정학 > 🟠 실적발표 > 🟡 경제지표/무역 > 🔵 기업뉴스)
3. 섹터별 시장 영향 분석 (각 2-3문장)
4. 빅뉴스 판단: 전쟁선포, 봉쇄현실화, 긴급금리결정, 대형파산, 서킷브레이커

JSON으로만 응답:
{{"top10":[{{"label":"🔴 전쟁/지정학","source":"로이터","time":"5분 전","title":"제목"}}],"rumors":[{{"source":"SAVE","time":"10분 전","title":"제목"}}],"impact":[{{"sector":"🛢️ 에너지","analysis":"내용"}}],"is_big_news":false,"big_news_items":[]}}"""}]
    )
    raw = response.content[0].text.strip()
    match = re.search(r'\{.*\}', raw, re.DOTALL)
    return json.loads(match.group() if match else raw)

def send_hourly_summary(data):
    payload = {'embeds': [
        {'title': '📊 세이브티커 주요 뉴스 — 정기 요약',
         'description': f"AI 선별 중요 뉴스 **{len(data['top10'])}건** | {datetime.now().strftime('%Y-%m-%d %H:%M')}",
         'color': 0x2B82D9,
         'fields': [{'name': f"{i+1}. {n['label']} · {n['source']} · {n['time']}", 'value': n['title'], 'inline': False} for i, n in enumerate(data['top10'])]},
        {'title': '🔸 카더라 (미확인 정보)',
         'description': '\n'.join([f"{i+1}. [{n['source']} · {n['time']}] {n['title']}" for i, n in enumerate(data['rumors'])]) or '이번 주기에 카더라 없음',
         'color': 0x888888, 'footer': {'text': '카더라는 미확인 정보입니다.'}},
        {'title': '🧠 AI 시장 영향 분석', 'description': '위 뉴스 기반 예상 시장 영향입니다.',
         'color': 0x57F287,
         'fields': [{'name': item['sector'], 'value': item['analysis'], 'inline': False} for item in data['impact']],
         'footer': {'text': '본 분석은 AI 예측이며 투자 조언이 아닙니다.'}}]}
    requests.post(DISCORD_WEBHOOK, json=payload)

def send_bignews_alert(data):
    payload = {'content': '@everyone', 'embeds': [{'title': '🚨 긴급 빅뉴스 알림',
        'description': f"시장에 즉각적인 영향을 줄 수 있는 중요 뉴스\n{datetime.now().strftime('%Y-%m-%d %H:%M')}",
        'color': 0xFF0000,
        'fields': [{'name': f"{i+1}. {n.get('source','')} · {n.get('time','')}", 'value': n['title'], 'inline': False} for i, n in enumerate(data['big_news_items'])],
        'footer': {'text': '세이브티커 빅뉴스 알림'}}]}
    requests.post(DISCORD_WEBHOOK, json=payload)

async def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else 'hourly'
    print(f"실행 모드: {mode} | {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    text = await get_news()
    news = parse_news(text)
    print(f"뉴스 {len(news)}개 추출")
    if not news:
        print("뉴스를 가져오지 못했습니다."); return
    data = filter_news_with_claude(news)
    if mode == 'bignews':
        if data.get('is_big_news') and data.get('big_news_items'):
            send_bignews_alert(data)
        else:
            print("빅뉴스 없음")
    else:
        send_hourly_summary(data)

if __name__ == '__main__':
    asyncio.run(main())