const $ = selector => document.querySelector(selector);
const input = $('#container');
const trackButton = $('#track');
const main = $('#main');
const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char =>
    ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'})[char]
);

async function api(path, method = 'GET', data) {
    const response = await fetch('/api' + path, {
        method,
        headers: data ? {'Content-Type': 'application/json'} : undefined,
        body: data ? JSON.stringify(data) : undefined,
        signal: AbortSignal.timeout(10000),
    });
    const body = await response.json();
    if (!response.ok) {
        throw new Error(typeof body.detail === 'string' ? body.detail : '请求失败，请稍后重试。');
    }
    return body;
}

function renderError(error, officialLinks = []) {
    main.innerHTML = '<section class="result"><p class="error" role="alert"></p></section>';
    main.querySelector('p').textContent = error.message;
    for (const {carrier, url} of officialLinks) {
        const paragraph = document.createElement('p');
        const link = document.createElement('a');
        link.href = url;
        link.target = '_blank';
        link.rel = 'noopener';
        link.style.color = 'var(--cyan)';
        link.textContent = `打开 ${carrier} 官网查询`;
        paragraph.append(link);
        main.querySelector('section').append(paragraph);
    }
}

function renderHistory(items) {
    $('#history').innerHTML = items.map(item => {
        const date = new Date(item.time).toLocaleString('zh-CN', {
            month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
        });
        return `<li class="item" data-no="${escapeHtml(item.container)}">
            <div class="number">${escapeHtml(item.container)}</div>
            <div class="meta"><span>${escapeHtml(item.carrier)}</span><span>${escapeHtml(date)}</span></div>
            ${item.note ? `<div class="note">📝 ${escapeHtml(item.note)}</div>` : ''}
            <div class="actions"><button data-note="${escapeHtml(item.id)}">备注</button>
            <button data-delete="${escapeHtml(item.id)}">删除</button></div></li>`;
    }).join('') || '<li class="item" style="color:#64748b;text-align:center">暂无查询记录</li>';
}

async function refreshHistory() {
    renderHistory((await api('/history')).items);
}

function renderResult(result) {
    const events = (result.events || []).map(event => {
        const [name, when] = String(event.milestone || '').split('\n', 2);
        return `<li><b>${escapeHtml(name || '状态更新')}</b>
            <small>${escapeHtml(event.loc)}${when ? ' · ' + escapeHtml(when) : ''}</small></li>`;
    }).join('');
    main.innerHTML = `<section class="result"><h2>${escapeHtml(result.container)}</h2>
        <p>${escapeHtml(result.carrier)}${result.updated ? ' · ' + escapeHtml(result.updated) : ''}
        ${result.cached ? ' · 本地缓存' : ''}</p>
        <p>${escapeHtml(result.status || '暂无最新状态')}</p>
        <div class="route"><strong>${escapeHtml(result.from_port || '—')}</strong>
        <span>→</span><strong>${escapeHtml(result.to_port || '—')}</strong></div>
        <ul class="events">${events || '<li><small>暂无可显示的运踪节点。</small></li>'}</ul></section>`;
}

async function waitForJob(job) {
    const path = '/jobs/' + encodeURIComponent(job.id);
    const deadline = Date.now() + 285000;
    while (Date.now() < deadline) {
        if (job.status === 'done') return job.result;
        if (job.status === 'error') throw new Error(job.error || '实时查询失败，请稍后重试。');
        await new Promise(resolve => setTimeout(resolve, 1000));
        job = await api(path);
    }
    throw new Error('等待查询结果超时，请重新查询。');
}

async function track() {
    if (trackButton.disabled) return;
    const container = input.value.replace(/\s+/g, '').toUpperCase();
    const carrier = $('#carrier').value;
    const manual = ['oocl', 'hapag', 'one', 'zim'].includes(carrier) ||
        (carrier === 'auto' && /^(OOLU|OOCU|HLCU|HLXU|ONEU|ZIMU)/.test(container));
    const popup = manual ? window.open('about:blank', '_blank') : null;
    if (popup) popup.opener = null;
    trackButton.disabled = true;
    main.innerHTML = '<section class="result loading" role="status"><div class="spinner"></div><h2>正在查询运踪</h2></section>';
    let officialLinks = [];
    try {
        const response = await api('/track', 'POST', {container, carrier});
        officialLinks = response.official_links || [];
        const result = response.result || await waitForJob(response.job);
        if (result.manual_url) {
            if (popup && !popup.closed) popup.location.replace(result.manual_url);
            main.innerHTML = `<section class="result" role="status"><h2>${escapeHtml(result.container)}</h2>
                <p>${escapeHtml(result.carrier)}</p>
                ${popup && !popup.closed ? '<p>官方查询页已在新窗口打开。</p>' : ''}
                <p><a target="_blank" rel="noopener" style="color:var(--cyan)"
                    href="${escapeHtml(result.manual_url)}">打开官网查询</a></p></section>`;
        } else {
            popup?.close();
            renderResult(result);
        }
        await refreshHistory();
    } catch (error) {
        popup?.close();
        renderError(error, officialLinks);
    } finally {
        trackButton.disabled = false;
    }
}

trackButton.addEventListener('click', track);
input.addEventListener('keydown', event => {
    if (event.key === 'Enter') track();
});
document.addEventListener('keydown', async event => {
    if (!(event.ctrlKey || event.metaKey) || document.activeElement === input) return;
    switch (event.key.toLowerCase()) {
        case 'a':
            event.preventDefault();
            input.focus();
            input.select();
            break;
        case 'v':
            if (!navigator.clipboard) return;
            event.preventDefault();
            try {
                input.value = await navigator.clipboard.readText();
                input.focus();
            } catch {
                input.focus();
            }
            break;
    }
});

$('#history').addEventListener('click', async event => {
    const item = event.target.closest('[data-no]');
    if (!item) return;
    const {note, delete: remove} = event.target.dataset;
    try {
        if (note) {
            const value = prompt('备注', item.querySelector('.note')?.textContent.replace('📝 ', '') || '');
            if (value !== null) renderHistory((await api('/history/' + encodeURIComponent(note), 'PATCH', {note: value})).items);
        } else if (remove) {
            renderHistory((await api('/history/' + encodeURIComponent(remove), 'DELETE')).items);
        } else {
            input.value = item.dataset.no;
            track();
        }
    } catch (error) {
        renderError(error);
    }
});

$('#clear').addEventListener('click', async () => {
    if (!confirm('确定清空所有查询历史？')) return;
    try {
        renderHistory((await api('/history', 'DELETE')).items);
    } catch (error) {
        renderError(error);
    }
});

refreshHistory().catch(renderError);
