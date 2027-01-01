import {chart, collection, escapeHtml, fmtCompact, snapshot} from './series.js?v=20270101';

const $ = id=>document.getElementById(id);
const names = {openai:'Codex', anthropic:'Claude Code', gemini:'Gemini'};

function renderProvider(p){
  const sub = chart(p.subscription_series);
  const api = chart(p.usage_series);
  const state = collection(p);
  const billing = p.billing || {};
  const usage = billing.usage;
  const cost = billing.month_to_date_cost;
  const amount = n=>n===null ? '미연결' : `최근 24h ${fmtCompact(n)} tokens`;
  const subCost = sub.total && p.subscription_series.window_cost ? ` · $${p.subscription_series.window_cost}` : '';
  const apiMeta = usage?.available
    ? `30일 ${fmtCompact(usage.total_tokens)}${cost!==undefined?' · $'+cost:''}${api.total!==null?' · 최근 24h '+fmtCompact(api.total):''}`
    : amount(api.total);
  const title = names[p.id] || p.label || p.id;
  return `<article class="card provider provider-${escapeHtml(p.id)}">
    <div class="card-head"><h3>${escapeHtml(p.label || p.id)}</h3>${state.badge}</div>
    <div class="series">
      <div class="series-head"><span>${escapeHtml(title)} 구독 · 5분</span><em title="${sub.total ?? '—'} tokens">${escapeHtml(amount(sub.total)+subCost)}</em></div>
      ${sub.html}
      <div class="activity">${state.last}</div>
      <div class="sources">${state.source}</div>
    </div>
    <div class="series">
      <div class="series-head"><span>API 종량제 · 5분</span><em>${escapeHtml(apiMeta)}</em></div>
      ${api.html}
    </div>
  </article>`;
}

async function refresh(){
  try{
    const data = await snapshot();
    const updated = new Date(data.updated_at).toLocaleString('ko-KR');
    const stale = data.stale || data.overall==='warn';
    const failed = data.overall && data.overall!=='ok' && data.overall!=='warn';
    $('hero').className = `hero status-${failed?'bad':stale?'warn':'ok'}`;
    $('overallTitle').textContent = failed ? 'Token data unavailable' : stale ? 'Token data stale' : 'Token usage telemetry';
    $('overallDetail').textContent = `최근 24시간 · 5분 단위 · 마지막 갱신 ${updated}`;
    $('providers').innerHTML = data.providers.map(renderProvider).join('');
    const events = (data.events || []).slice(-12).reverse();
    $('updatedAt').textContent = events.length ? '마지막 이벤트 ' + new Date(events[0].time).toLocaleString('ko-KR') : '—';
    $('events').innerHTML = events.length ? events.map(e=>`<li>${escapeHtml(e.time)} — ${escapeHtml(e.message || JSON.stringify(e))}</li>`).join('') : '<li>최근 이벤트 없음</li>';
  }catch(err){
    $('hero').className = 'hero status-bad';
    $('overallTitle').textContent = 'Token status unavailable';
    $('overallDetail').textContent = String(err);
    $('providers').replaceChildren();
  }
}
refresh();
setInterval(refresh, 60000);
