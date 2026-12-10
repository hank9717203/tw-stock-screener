import requests, time, json, sys, os
sys.path.insert(0, os.getcwd())
S=requests.Session(); S.headers["User-Agent"]="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"
for q in ["佳能","2374","台積電","高端疫苗"]:
    r=S.get("https://ess.api.cnyes.com/ess/api/v1/news/keyword",params={"q":q,"limit":5,"page":1},timeout=20)
    js=r.json(); items=js["data"]["items"]
    print("CNYES",q,r.status_code,len(items),"keys",list(items[0].keys()) if items else None)
    for it in items[:4]: print("   ",it.get("newsId"),it.get("publishAt"),it.get("title")[:50],"| stock",it.get("stock") or it.get("market"))
    time.sleep(1)
import screener as s
s.SESSION.headers.update(S.headers)
for c,nm in [('2374','佳能'),('6547','高端疫苗'),('3702','大聯大'),('2451','創見'),('1316','上曜')]:
    time.sleep(5)
    try: it=s.fetch_news(c,nm); print("GOOGLE",c,len(it))
    except Exception as e: print("GOOGLE",c,"ERR",str(e)[:60])
