(function () {
  'use strict';
  var tg = window.Telegram && window.Telegram.WebApp;
  var root = document.getElementById('content');
  var symbol = '€';
  var format = new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;  // never innerHTML
    return n;
  }
  function money(v) { return format.format(Number(v)) + ' ' + symbol; }
  function line(label, value) {
    var l = el('div', 'line');
    l.append(label, el('span', 'amount', money(value)));
    return l;
  }
  function notice(text) { root.replaceChildren(el('p', 'notice', text)); }

  function monthCard(m) {
    var box = el('section', 'group month');
    box.append(line(el('h2', '', m.name), m.saved), el('div', 'status right', 'saved'));
    [['Came in', m.income], ['Spent', m.expenses], ['Invested', m.invested]].forEach(function (x) {
      if (!Number(x[1])) return;
      var row = el('div', 'row');
      row.append(line(el('span', '', x[0]), x[1]));
      box.append(row);
    });
    if (!m.categories.length) return box;
    box.append(el('h3', '', 'Where it goes'));
    var top = Math.max.apply(null, m.categories.map(function (c) { return Number(c.value); }));
    m.categories.forEach(function (c) {
      var row = el('div', 'row'), track = el('div', 'track'), fill = el('span');
      fill.style.width = (100 * Number(c.value) / top) + '%';
      track.setAttribute('aria-hidden', 'true');
      track.append(fill);
      row.append(line(el('span', 'name', c.name), c.value), track);
      box.append(row);
    });
    return box;
  }

  function draw(d) {
    symbol = d.symbol || symbol;
    if (!d.groups.length) { notice('No accounts yet.'); return; }
    var head = el('header', 'head');
    head.append(el('h1', '', 'My money'), el('div', 'total', money(d.total)));
    var bar = el('div', 'bar');
    bar.setAttribute('aria-hidden', 'true');
    d.groups.forEach(function (g) {
      if (Number(g.total) <= 0) return;
      var s = el('span', g.key);
      s.style.flexGrow = g.total;
      bar.append(s);
    });
    head.append(bar);
    var nodes = [head];
    d.groups.forEach(function (g) {
      var box = el('section', 'group ' + g.key);
      box.append(line(el('h2', '', g.title.replace(/^\S+\s/, '')), g.total));
      g.rows.forEach(function (r) {
        var row = el('div', 'row');
        row.append(line(el('span', 'name', r.name), r.value));
        if (r.detail) row.append(el('div', 'status', r.detail));
        row.append(el('div', 'status', r.status));
        box.append(row);
      });
      nodes.push(box);
    });
    if (d.month) nodes.push(monthCard(d.month));
    root.replaceChildren.apply(root, nodes);
  }

  if (!tg || !tg.initData) { notice('Open this screen from the Telegram bot.'); return; }
  tg.ready();
  tg.expand();
  fetch('/app/data', { method: 'POST', headers: { 'X-Telegram-Init-Data': tg.initData } })
    .then(function (r) {
      if (r.status === 403) { notice('The session expired. Close the screen and open it again.'); return; }
      if (!r.ok) throw new Error(String(r.status));
      return r.json().then(draw);
    })
    .catch(function () { notice('Could not load the balances. Try again in a minute.'); });
})();
