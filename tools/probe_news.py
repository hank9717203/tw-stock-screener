import requests, time
S=requests.Session(); S.headers["User-Agent"]="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"
tests=[("yahoo_rss","https://tw.stock.yahoo.com/rss",{"s":"2330.TW"}),
("yahoo_rss2","https://tw.stock.yahoo.com/rss",{"s":"2374"}),
("cnyes_kw","https://ess.api.cnyes.com/ess/api/v1/news/keyword",{"q":"佳能","limit":5,"page":1}),
("cnyes_stock","https://api.cnyes.com/media/api/v1/newslist/category/tw_stock",{"limit":3}),
]
for n,u,p in tests:
    try:
        r=S.get(u,params=p,timeout=20); print("==",n,r.status_code,r.headers.get("content-type"),len(r.content)); print("BODY",r.text[:500].replace("\n"," "))
    except Exception as e: print("==",n,"ERR",e)
import screener as s
s.SESSION.headers.update(S.headers)
for i,(c,nm) in enumerate([('2374','佳能'),('6547','高端疫苗'),('3702','大聯大'),('2451','創見'),('1316','上曜')]):
    time.sleep(4)
    try: it=s.fetch_news(c,nm); print("google",c,len(it))
    except Exception as e: print("google",c,"ERR",str(e)[:80])
