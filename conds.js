/* 選股條件的共用定義：選股頁（產生時內嵌）與模擬下單頁（買進時條件紀錄）共用同一份，避免兩邊判斷不一致。
 * 每檔股票一列陣列，欄位順序見 C；和 screener.py 的 cond_values() 對應，新增欄位要兩邊一起改。
 */
// 欄位索引
const C={code:0,name:1,mkt:2,close:3,chg:4,vol:5,ry:6,r20:7,pos:8,ma20s:9,a60:10,d120:11,hist:12,shrink:13,K:14,D:15,xago:16,big:17,bigp:18,dd60:19,hl:20,a20:21,ma20sp:22,dry:23,sq:24,difup:25,brk:26,f5:27,t5:28,i5:29,i5r:30,i1:31,tdays:32,fdays:33,mchg5:34,sbr:35,f1:36,lim:37,val:38,align:39,nh20:40,amp10:41,up60:42};
// 條件定義：id、名稱、參數、判斷函式；na = 缺這項資料，無法判斷（只用在買進時條件紀錄）
const DEFS=[
 {id:"big",na:(r,p)=>r[C.big]==null||(p.bigInc&&r[C.bigp]==null),name:"大戶持股 400張以上",params:[{k:"bigMin",pre:"比例 ≥",suf:"%",step:1},{k:"bigInc",type:"cb",label:"較上週增加"}],
  test:(r,p)=>r[C.big]!=null&&r[C.big]>=p.bigMin&&(!p.bigInc||r[C.bigp]==null||r[C.big]>r[C.bigp])},
 {id:"vol",name:"當日成交量",params:[{k:"minVol",pre:">",suf:"張",step:100}],test:(r,p)=>r[C.vol]>p.minVol},
 {id:"ry",name:"昨日量倍率",params:[{k:"ry",pre:"≥",suf:"倍",step:.1}],test:(r,p)=>r[C.ry]>=p.ry},
 {id:"r20",name:"20日均量倍率",params:[{k:"r20",pre:"≥",suf:"倍",step:.1}],test:(r,p)=>r[C.r20]>=p.r20},
 {id:"pos",name:"K棒收盤位置",params:[{k:"pos",pre:"≥",suf:"%",step:5}],test:(r,p)=>r[C.pos]>=p.pos},
 {id:"ma20",name:"MA20 走平或向上",params:[{k:"ma20",pre:"5日內下滑不超過",suf:"%",step:.1}],test:(r,p)=>r[C.ma20s]>=-p.ma20},
 {id:"ma60",name:"MA60 剛站回或突破",params:[{k:"ma60",pre:"站上 MA60 不超過",suf:"天",step:1}],test:(r,p)=>r[C.a60]>=1&&r[C.a60]<=p.ma60},
 {id:"ma120",name:"MA120 重要支撐",params:[{k:"ma120",pre:"在 MA120 之上",suf:"% 以內",step:1}],test:(r,p)=>r[C.d120]!=null&&r[C.d120]>=0&&r[C.d120]<=p.ma120},
 {id:"macd",name:"MACD 紅柱",params:[{k:"macdG",type:"cb",label:"綠柱收斂也納入，連續縮短"},{k:"macd",suf:"天",step:1}],
  test:(r,p)=>r[C.hist]>0||(p.macdG&&r[C.shrink]>=p.macd)},
 {id:"kd",name:"KD 黃金交叉、K>D",params:[{k:"kd",pre:"交叉發生在近",suf:"日內",step:1}],test:(r,p)=>r[C.K]>r[C.D]&&r[C.xago]!=null&&r[C.xago]<p.kd},
 {id:"up60",name:"離 60 日低點不遠",params:[{k:"up60",pre:"離 60 日最低價漲幅不超過",suf:"%",step:5}],test:(r,p)=>r[C.up60]!=null&&r[C.up60]<=p.up60},
 // ---- 起漲點用 ----
 {id:"dd60",grp:"起漲點",name:"前段跌深",params:[{k:"dd60",pre:"距 60 日最高價跌幅 ≥",suf:"%",step:5}],test:(r,p)=>r[C.dd60]!=null&&r[C.dd60]<=-p.dd60},
 {id:"hl",name:"底部墊高",params:[{type:"txt",label:"近 5 日最低價高於前 20 日最低價"}],test:r=>r[C.hl]!=null&&r[C.hl]>0},
 {id:"a20",name:"剛站回 MA20",params:[{k:"a20",pre:"站上 MA20 不超過",suf:"天",step:1}],test:(r,p)=>r[C.a20]>=1&&r[C.a20]<=p.a20},
 {id:"flat",name:"MA20 下彎趨緩",params:[{type:"txt",label:"近 5 日 MA20 跌幅比前 5 日小（或已轉上）"}],test:r=>r[C.ma20s]!=null&&r[C.ma20sp]!=null&&r[C.ma20s]>r[C.ma20sp]},
 {id:"dry",name:"先量縮",params:[{k:"dry",pre:"前 5 日均量 ≤ 20 日均量 ×",suf:"倍",step:.1}],test:(r,p)=>r[C.dry]!=null&&r[C.dry]<=p.dry},
 {id:"sq",name:"波動收斂",params:[{k:"sq",pre:"布林帶寬 ≤ 10 日前 ×",suf:"倍",step:.1}],test:(r,p)=>r[C.sq]!=null&&r[C.sq]<=p.sq},
 {id:"mom",name:"MACD 紅柱或 DIF 連升",params:[{k:"difup",pre:"DIF 連續上升 ≥",suf:"天",step:1}],test:(r,p)=>r[C.hist]>0||r[C.difup]>=p.difup},
 {id:"up",name:"當日漲幅",params:[{k:"up",pre:"≥",suf:"%",step:.5}],test:(r,p)=>r[C.chg]>=p.up},
 {id:"brk",name:"突破 10 日高",params:[{type:"txt",label:"收盤高於前 10 日最高收盤價"}],test:r=>r[C.brk]!=null&&r[C.brk]>0},
 // ---- 當沖候選用 ----
 {id:"val",grp:"當沖",name:"成交值",params:[{k:"minVal",pre:"≥",suf:"億元",step:1}],test:(r,p)=>r[C.val]!=null&&r[C.val]>=p.minVal},
 {id:"align",name:"均線多頭排列",params:[{type:"txt",label:"MA5 > MA20 > MA60，且收盤在 MA5 之上"}],test:r=>r[C.align]===1},
 {id:"nh20",name:"接近 20 日高點",params:[{k:"nh20",pre:"收盤距 20 日最高價",suf:"% 以內",step:1}],test:(r,p)=>r[C.nh20]!=null&&r[C.nh20]>=-p.nh20},
 {id:"amp",name:"平均振幅",params:[{k:"amp",pre:"近 10 日平均振幅 ≥",suf:"%",step:.5}],test:(r,p)=>r[C.amp10]!=null&&r[C.amp10]>=p.amp},
 // ---- 籌碼 ----
 {id:"inst5",na:r=>r[C.i5]==null,grp:"籌碼",name:"三大法人近 5 日買超",params:[{k:"i5r",pre:"買超佔 5 日成交量 ≥",suf:"%",step:1}],test:(r,p)=>r[C.i5]!=null&&r[C.i5]>0&&(r[C.i5r]??0)>=p.i5r},
 {id:"inst1",na:r=>r[C.i1]==null,name:"今日三大法人買超",params:[{type:"txt",label:"外資＋投信＋自營商今日合計買超"}],test:r=>r[C.i1]!=null&&r[C.i1]>0},
 {id:"fgn",na:r=>r[C.f5]==null,name:"外資近 5 日買超",params:[{type:"txt",label:"外資（含外資自營商）5 日合計 > 0"}],test:r=>r[C.f5]!=null&&r[C.f5]>0},
 {id:"trust",na:r=>r[C.t5]==null,name:"投信連續買超",params:[{k:"tdays",pre:"連買 ≥",suf:"天",step:1}],test:(r,p)=>r[C.tdays]>=p.tdays},
 {id:"f1buy",na:r=>r[C.f1]==null,name:"今日外資買超",params:[{k:"f1b",pre:"外資（含外資自營商）今日買超 >",suf:"張",step:50}],test:(r,p)=>r[C.f1]!=null&&r[C.f1]>p.f1b},
 {id:"f1sell",na:r=>r[C.f1]==null,name:"今日外資賣超",params:[{k:"f1s",pre:"外資（含外資自營商）今日賣超 >",suf:"張",step:50}],test:(r,p)=>r[C.f1]!=null&&r[C.f1]<-p.f1s},
 {id:"limdn",name:"收盤跌停",params:[{type:"txt",label:"今天收在跌停價"}],test:r=>r[C.lim]===-1},
 {id:"limup",name:"收盤漲停",params:[{type:"txt",label:"今天收在漲停價"}],test:r=>r[C.lim]===1},
 {id:"mrg",na:r=>r[C.mchg5]==null,name:"融資減少（籌碼沉澱）",params:[{k:"mchg5",pre:"融資餘額 5 日變化 ≤",suf:"%",step:1}],test:(r,p)=>r[C.mchg5]!=null&&r[C.mchg5]<=p.mchg5},
];
const ORIG=["big","vol","ry","r20","pos","ma20","ma60","ma120","macd","kd"];
// 原始條件（2026-12-08）的數值；和 screener.py 的參數預設值相同
const ORIG_P={minVol:1000,ry:2,r20:1.5,pos:60,ma20:.3,ma60:3,ma120:10,macd:2,macdG:true,kd:3,bigMin:0,bigInc:true};
// 其他條件的預設數值
const COND_P={up60:25,macdG:true,minVal:3,nh20:8,amp:5,dd60:20,a20:3,dry:.8,sq:1,difup:3,up:2,i5r:0,tdays:1,mchg5:0,f1b:0,f1s:0};
// 各條件的實際數值說明
function condDet(r){const f=(x,n=2)=>x==null?"—":Number(x).toLocaleString("zh-TW",{minimumFractionDigits:n,maximumFractionDigits:n});
  return {big:`大戶 ${f(r[C.big])}%`+(r[C.bigp]!=null?`，上週 ${f(r[C.bigp])}%`:"（無上週資料）"),vol:`${f(r[C.vol],0)} 張`,ry:`${f(r[C.ry])} 倍`,r20:`${f(r[C.r20])} 倍`,
    pos:`${f(r[C.pos],1)}%`,ma20:`5 日變化 ${f(r[C.ma20s])}%`,ma60:r[C.a60]?`已站上 ${r[C.a60]} 天`:"在 MA60 之下",ma120:`距 MA120 ${f(r[C.d120])}%`,
    macd:r[C.hist]>0?"紅柱":(r[C.shrink]?`綠柱縮短 ${r[C.shrink]} 天`:"綠柱擴大"),up60:`離 60 日低 ${f(r[C.up60])}%`,dd60:`距 60 日高 ${f(r[C.dd60])}%`,hl:r[C.hl]==null?"—":`近 5 日低點比前段低點 ${r[C.hl]>0?"高":"低"} ${f(Math.abs(r[C.hl]))}%`,
    a20:r[C.a20]?`已站上 MA20 ${r[C.a20]} 天`:"在 MA20 之下",flat:`MA20 近 5 日 ${f(r[C.ma20s])}%，前 5 日 ${f(r[C.ma20sp])}%`,
    dry:`前 5 日均量為 20 日均量的 ${f(r[C.dry])} 倍`,sq:`布林帶寬為 10 日前的 ${f(r[C.sq])} 倍`,mom:(r[C.hist]>0?"紅柱，":"綠柱，")+`DIF 連升 ${r[C.difup]} 天`,
    up:`今日 ${r[C.chg]>0?"+":""}${f(r[C.chg])}%`,
    inst5:r[C.i5]==null?"無籌碼資料":`5 日合計 ${r[C.i5]>0?"+":""}${f(r[C.i5],0)} 張（佔成交量 ${f(r[C.i5r],1)}%）`,
    inst1:r[C.i1]==null?"無籌碼資料":`今日 ${r[C.i1]>0?"+":""}${f(r[C.i1],0)} 張`,
    fgn:r[C.f5]==null?"無籌碼資料":`外資 5 日 ${r[C.f5]>0?"+":""}${f(r[C.f5],0)} 張，連買 ${r[C.fdays]} 天`,
    trust:r[C.t5]==null?"無籌碼資料":`投信 5 日 ${r[C.t5]>0?"+":""}${f(r[C.t5],0)} 張，連買 ${r[C.tdays]} 天`,
    f1buy:r[C.f1]==null?"無籌碼資料":`外資今日 ${r[C.f1]>0?"+":""}${f(r[C.f1],0)} 張`,
    f1sell:r[C.f1]==null?"無籌碼資料":`外資今日 ${r[C.f1]>0?"+":""}${f(r[C.f1],0)} 張`,
    limdn:r[C.lim]===-1?"今天收跌停":`今日 ${r[C.chg]>0?"+":""}${f(r[C.chg])}%`,
    limup:r[C.lim]===1?"今天收漲停":`今日 ${r[C.chg]>0?"+":""}${f(r[C.chg])}%`,
    mrg:r[C.mchg5]==null?"無融資資料":`融資 5 日 ${r[C.mchg5]>0?"+":""}${f(r[C.mchg5])}%，券資比 ${f(r[C.sbr])}%`,brk:`收盤比前 10 日最高收盤 ${r[C.brk]>0?"高":"低"} ${f(Math.abs(r[C.brk]??0))}%`,
    kd:`K ${f(r[C.K],1)}／D ${f(r[C.D],1)}，`+(r[C.xago]==null?"近 10 日無黃金交叉":r[C.xago]===0?"今天黃金交叉":`${r[C.xago]} 天前黃金交叉`)};
}
