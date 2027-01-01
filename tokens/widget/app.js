import {chart, collection, escapeHtml, fmtCompact, snapshot} from '../series.js?v=20270101';

const $ = id=>document.getElementById(id);
const fmtMoney = n=>Number.isFinite(n) ? '$'+n.toLocaleString('en-US',{maximumFractionDigits:n>=100?0:2}) : '—';

function renderProvider(p){
  const sub = chart(p.subscription_series, true);
  const api = chart(p.usage_series, true);
  const billing = p.billing || {};
  const state = collection(p);
  return `<article class="provider provider-${escapeHtml(p.id)}">
    <div class="provider-head">
      <h2>${escapeHtml(p.label || p.id)}</h2>${state.badge}
    </div>
    <div class="row">
      <div class="metric"><span>30d API</span><b>${fmtCompact(billing.usage?.total_tokens)} tokens</b></div>
      <div class="metric"><span>Cost</span><b>${fmtMoney(billing.month_to_date_cost)}</b></div>
    </div>
    <div class="metric"><span>API 24h</span><b>${fmtCompact(api.total)} tokens</b></div>
    ${api.html}
    <div class="metric"><span>구독 24h</span><b>${fmtCompact(sub.total)} tokens</b></div>
    ${sub.html}
    <div class="note" title="${state.source}">${state.last}</div>
  </article>`;
}

async function refresh(){
  try{
    const d = await snapshot();
    const overall = d.stale ? 'warn' : (d.overall || 'unknown');
    $('widget').className = `widget status-${overall==='ok'?'ok':overall==='warn'?'warn':'bad'}`;
    $('title').textContent = overall === 'ok' ? 'Token usage telemetry' : overall === 'warn' ? 'Token data stale' : 'Token data unavailable';
    $('detail').textContent = '최근 24시간 · 5분 단위';
    $('updatedAt').textContent = new Date(d.updated_at).toLocaleString('ko-KR', {month:'short', day:'numeric', hour:'2-digit', minute:'2-digit'});
    $('providers').innerHTML = d.providers.map(renderProvider).join('');
  }catch(err){
    $('widget').className = 'widget status-bad';
    $('title').textContent = 'Token status unavailable';
    $('detail').textContent = String(err);
    $('providers').replaceChildren();
  }
}
refresh();
setInterval(refresh, 60000);
