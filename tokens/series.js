// Both views use the same 5-minute samples for the labels and bars.
const local = new URL('../data/', import.meta.url);
const remote = 'https://raw.githubusercontent.com/jehyunlee/dashboards/data/data/';
const intervals = 288;
const staleMs = 30 * 60 * 1000;
const dateFormat = new Intl.DateTimeFormat('ko-KR', {
  month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});

export function escapeHtml(s){
  return String(s ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
}

export function fmtCompact(n){
  if(!Number.isFinite(n)) return '—';
  if(n >= 1e9) return (n/1e9).toFixed(n>=1e10?0:1)+'B';
  if(n >= 1e6) return (n/1e6).toFixed(n>=1e7?0:1)+'M';
  if(n >= 1e3) return (n/1e3).toFixed(n>=1e4?0:1)+'K';
  return String(Math.round(n));
}

async function readLatest(name){
  const results = await Promise.allSettled([local,remote].map(async base => {
    const response = await fetch(new URL(`${name}.json?t=${Date.now()}`,base), {cache:'no-store'});
    if(!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    if(!Number.isFinite(Date.parse(data.updated_at)) || !data.providers) throw new Error('잘못된 수집 데이터');
    return data;
  }));
  return results.filter(r=>r.status==='fulfilled').map(r=>r.value)
    .sort((a,b)=>Date.parse(b.updated_at)-Date.parse(a.updated_at))[0];
}

function usable(series){
  return !!series?.available && Array.isArray(series.points) && series.points.length > 0;
}

export function mergeSeries(base, overlay){
  if(!usable(overlay)) return base;
  if(!usable(base)) return overlay;
  // The two documents may reach the CDN at different times. Keep the newest
  // period and count each repeated bucket once, not once per snapshot.
  const newest = Date.parse(overlay.points.at(-1).t) >= Date.parse(base.points.at(-1).t) ? overlay : base;
  const samples = new Map();
  for(const p of [...base.points,...overlay.points]){
    samples.set(p.t, Math.max(samples.get(p.t) || 0, Number(p.tokens) || 0));
  }
  const points = [...samples].sort(([a],[b]) => Date.parse(a)-Date.parse(b)).slice(-intervals)
    .map(([t,tokens])=>({t,tokens}));
  const total = points.reduce((sum,p)=>sum+p.tokens,0);
  const series = {...newest, points, window_tokens:total};
  if(total !== newest.window_tokens || !total || points.length !== newest.points.length) delete series.window_cost;
  return series;
}

export async function snapshot(){
  const [base, mac] = await Promise.all([readLatest('tokens'),readLatest('gjc_macbook')]);
  if(!Array.isArray(base?.providers)) throw new Error('공급자별 집계 자료를 읽지 못했습니다.');
  const newer = mac && Date.parse(mac.updated_at) >= Date.parse(base.updated_at);
  const updated = newer ? mac.updated_at : base.updated_at;
  const providers = base.providers.map(p=>{
    const local = mac?.providers?.[p.id];
    const subscription = mergeSeries(p.subscription_series,local?.subscription_series);
    const usage = mergeSeries(p.usage_series,local?.usage_series);
    const billing = newer && p.id==='gemini' && local?.billing?.available ? local.billing : p.billing;
    return {...p, subscription_series:subscription, usage_series:usage, billing};
  });
  return {...base, providers, updated_at:updated, stale:Date.now()-Date.parse(updated)>staleMs};
}

export function collection(p){
  const series = p.subscription_series;
  const endpoint = Date.parse(series?.points?.at(-1)?.t);
  const stale = Number.isFinite(endpoint) && Date.now()-endpoint>staleMs;
  const status = !usable(series) ? 'missing' : stale ? 'stale' : series.collection_status || 'unknown';
  const text = {ok:'수집 정상',partial:'일부 누락',missing:'원본 미연결',stale:'갱신 지연',unknown:'상태 미확인'}[status];
  const times = [series?.last_active_bin, ...(series?.points || []).filter(x=>x.tokens>0).map(x=>x.t)]
    .map(t=>Date.parse(t)).filter(Number.isFinite);
  const last = times.length ? `마지막 사용 구간 · ${dateFormat.format(Math.max(...times))}`
    : status==='ok' ? '최근 30일 사용 기록 없음' : '마지막 사용 확인 불가';
  return {badge:`<span class="badge ${status==='ok'?'ok':'warn'}">${escapeHtml(text)}</span>`,
    last:escapeHtml(last),source:escapeHtml(series?.source || ''),status};
}

export function chart(series, compact=false){
  const points = usable(series) ? series.points.slice(-intervals) : [];
  const values = points.map(p=>Math.max(0,Number(p.tokens)||0));
  const total = values.reduce((sum,n)=>sum+n,0);
  if(!total){
    const message = !points.length ? '수집 데이터 없음' : series.collection_status==='partial' || series.collection_status==='missing'
      ? '수집한 범위에 사용 기록 없음' : '최근 24시간 사용 기록 없음';
    return {total:points.length ? 0 : null, html:`<div class="empty-chart">${message}</div>`};
  }
  const peak = Math.max(...values);
  const bars = values.map((value,i)=>{
    const height = value ? Math.max(compact ? 8 : 3, value / peak * 100) : 0;
    const date = new Date(points[i].t);
    const time = Number.isFinite(date.getTime()) ? dateFormat.format(date) : '시간 미상';
    return `<rect class="bar" x="${i}" y="${100-height}" width="0.94" height="${height}"><title>${time} · ${value.toLocaleString('en-US')} tokens</title></rect>`;
  }).join('');
  const axis = compact ? '' : `<div class="yaxis"><span>${fmtCompact(peak)}</span><span>${fmtCompact(peak/2)}</span><span>0</span></div>`;
  const plot = `<svg class="plot" viewBox="0 0 ${points.length} 100" preserveAspectRatio="none" role="img" aria-label="최근 24시간 ${total.toLocaleString('ko-KR')} 토큰, 5분 단위">${bars}</svg>`;
  return {total, html:`<div class="chart">${axis}${plot}</div>`};
}
