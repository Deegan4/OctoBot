const H=3600;
export function step(rows,prev,hour){
 const prices=rows.filter(r=>r[0]<hour).sort((a,b)=>a[0]-b[0]).slice(-26);
 if(prices.length!==26||prices.some(([t,,,,p],i)=>t!==hour-(26-i)*H||!Number.isFinite(p)||p<=0)) throw Error('Missing or invalid candles');
 const close=prices.map(r=>r[4]);
 const mean=(end,n)=>close.slice(end-n,end).reduce((a,b)=>a+b,0)/n;
 const up=end=>mean(end,8)>mean(end,24);
 const price=close[25],t=hour-H;
 if(prev&&prev.t>=t)return null;
 let {cash,btc,fees}=prev||{cash:100,btc:0,fees:0};
 let action='Hold';
 if(prev&&prev.t!==t-H)action='Gap · skipped';
 else if(!btc&&up(25)&&!up(24)){
  const budget=cash*.25,net=budget/1.006;
  cash-=budget;fees+=budget-net;btc=net/(price*1.0005);action='Paper buy';
 }else if(btc&&!up(25)){
  const gross=btc*price*.9995;
  cash+=gross*.994;fees+=gross*.006;btc=0;action='Paper sell';
 }
 return {t,price,cash,btc,fees,action,equity:cash+btc*price};
}
export default {
 async scheduled(event,{DB}){
  const h=Math.floor(event.scheduledTime/3600000)*H;
  await DB.prepare('CREATE TABLE IF NOT EXISTS ledger (t INTEGER PRIMARY KEY, state TEXT NOT NULL)').run();
  const last=await DB.prepare('SELECT state FROM ledger ORDER BY t DESC LIMIT 1').first();
  const prev=last?JSON.parse(last.state):null;
  if(prev&&prev.t>=h-H)return;
  const response=await fetch('https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity=3600');
  if(!response.ok)throw Error('Price feed '+response.status);
  const s=step(await response.json(),prev,h);
  if(s)await DB.prepare('INSERT OR IGNORE INTO ledger VALUES (?,?)').bind(s.t,JSON.stringify(s)).run();
 },
 async fetch(req,{DB,DASHBOARD_PASSWORD:pw}){
  const headers={'Cache-Control':'no-store','Content-Type':'text/html; charset=utf-8','Content-Security-Policy':"default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"};
  if(!pw||pw.length<20)return new Response('Set DASHBOARD_PASSWORD in Worker secrets (20+ characters).',{status:503});
  const hash=x=>crypto.subtle.digest('SHA-256',new TextEncoder().encode(x));
  const got=new Uint8Array(await hash(req.headers.get('Authorization')||''));
  const want=new Uint8Array(await hash('Basic '+btoa('paper:'+pw)));
  if(got.reduce((v,x,i)=>v|(x^want[i]),0))return new Response('Sign in',{status:401,headers:{'WWW-Authenticate':'Basic realm="AlphaTrade"'}});
  const exists=await DB.prepare("SELECT name FROM sqlite_master WHERE name='ledger'").first();
  const rows=exists?(await DB.prepare('SELECT state FROM ledger ORDER BY t DESC LIMIT 48').all()).results.map(r=>JSON.parse(r.state)):[];
  const s=rows[0],usd=x=>'$'+x.toFixed(2);
  return new Response(`<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="300"><title>AlphaTrade</title><style>body{background:#100d20;color:white;font:16px system-ui;padding:18px;max-width:640px;margin:auto}article{background:#2e2455;border-radius:20px;padding:20px}b{color:#80e9c8}p{color:#cec6ef}section{display:flex;justify-content:space-between;border-bottom:1px solid #443957;padding:14px 0;font-size:14px}</style><h2>AlphaTrade</h2><b>BTC/USD · PAPER ONLY</b><p>Coinbase hourly closes · UTC</p><article>${s?`Simulated equity<h1>${usd(s.equity)}</h1>Cash ${usd(s.cash)} · Fees ${usd(s.fees)}<p>${s.btc.toFixed(8)} BTC at ${usd(s.price)}</p>${Date.now()/1000-s.t>7800?'Stale feed · check Worker logs':'Last close'} ${new Date((s.t+3600)*1000).toISOString().slice(0,16).replace('T',' ')}`:'Waiting for first scheduled check'}</article><p>$100 start · 0.60% fee and 0.05% slippage per side. Simulated fills only.</p>${rows.map(r=>`<section><span>${new Date((r.t+3600)*1000).toISOString().slice(5,16).replace('T',' ')}</span><b>${r.action}</b>${usd(r.equity)}</section>`).join('')}`,{headers})
 }
}
