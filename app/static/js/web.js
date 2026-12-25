/* Charts and small helpers. The data comes in <script type="application/json" id="data">. */
(function () {
  'use strict';
  var $ = function (s) { return Array.prototype.slice.call(document.querySelectorAll(s)); };
  var MONTH = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  var DAY = 864e5;
  var exact = new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  var whole = new Intl.NumberFormat('en-US', { maximumFractionDigits: 0 });
  function money(v) { return exact.format(v) + ' ' + document.body.dataset.symbol; }

  // Forms
  $('[data-submit]').forEach(function (e) { e.addEventListener('change', function () { e.form.submit(); }); });
  $('[data-confirm]').forEach(function (e) {
    e.addEventListener(e.tagName === 'FORM' ? 'submit' : 'click', function (ev) {
      if (!window.confirm(e.dataset.confirm)) ev.preventDefault();
    });
  });
  $('form[method=post]').forEach(function (f) {  // a double tap must not save twice
    f.addEventListener('submit', function (ev) {
      if (ev.defaultPrevented) return;
      if (f.dataset.sent) { ev.preventDefault(); return; }
      f.dataset.sent = '1';
    });
  });
  window.addEventListener('pageshow', function () { $('form').forEach(function (f) { delete f.dataset.sent; }); });

  // Entry filter
  var search = document.getElementById('search'), internal = document.getElementById('internal');
  function filter() {
    var q = search.value.trim().toLowerCase(), any = false;
    $('.block').forEach(function (b) {
      var some = false;
      b.querySelectorAll('.entry').forEach(function (m) {
        var show = (!q || m.dataset.text.indexOf(q) >= 0) && (!m.dataset.internal || (internal && internal.checked));
        m.hidden = !show; some = some || show;
      });
      b.hidden = !some; any = any || some;
    });
    document.getElementById('nothing').hidden = any;
  }
  if (search) {
    search.addEventListener('input', filter);
    if (internal) internal.addEventListener('change', filter);
    $('[data-category]').forEach(function (b) {
      b.addEventListener('click', function () {
        search.value = search.value === b.dataset.category ? '' : b.dataset.category;
        filter(); search.scrollIntoView({ block: 'center' });
      });
    });
    filter();
  }

  // Charts
  var node = document.getElementById('data');
  if (!node || typeof Chart === 'undefined') return;
  var D = JSON.parse(node.textContent), drawn = [], range = 90;
  function css(n) { return getComputedStyle(document.documentElement).getPropertyValue(n).trim(); }
  function axis(extra) {
    return Object.assign({ border: { display: false }, grid: { color: css('--line') }, ticks: { color: css('--muted'), maxTicksLimit: 5,
      callback: function (v) { return whole.format(v); } } }, extra || {});
  }
  function tip(title) {
    return { backgroundColor: css('--text'), titleColor: css('--bg'), bodyColor: css('--bg'), padding: 10, displayColors: false,
      callbacks: { title: title, label: function (c) { return (c.dataset.label ? c.dataset.label + ': ' : '') + money(c.parsed.y); } } };
  }
  function day(x, short) {
    var d = new Date(x * DAY);
    return MONTH[d.getUTCMonth()] + ' ' + d.getUTCDate() + (short ? '' : ', ' + d.getUTCFullYear());
  }
  function line(c) {
    var points = D.history.map(function (p) { return { x: Date.parse(p[0]) / DAY, y: p[1] }; });
    var last = points[points.length - 1].x;
    var visible = range ? points.filter(function (p) { return p.x >= last - range; }) : points;
    var color = css(c.dataset.color || '--banks');
    return new Chart(c, { type: 'line',
      data: { datasets: [{ data: visible, borderColor: color, borderWidth: 2, backgroundColor: color + '1a', fill: true, tension: 0,
        pointRadius: visible.length < 3 ? 4 : 0, pointHoverRadius: 5, pointHoverBackgroundColor: color, pointHoverBorderColor: css('--card'), pointHoverBorderWidth: 2 }] },
      options: { responsive: true, maintainAspectRatio: false, animation: false, interaction: { mode: 'nearest', axis: 'x', intersect: false },
        scales: { x: { type: 'linear', min: visible[0].x, max: last, border: { display: false }, grid: { display: false },
          ticks: { color: css('--muted'), maxTicksLimit: 5, maxRotation: 0, precision: 0, callback: function (v) { return day(v, true); } } }, y: axis() },
        plugins: { legend: { display: false }, tooltip: tip(function (i) { return day(i[0].parsed.x); }) } } });
  }
  function bars(c) {
    var series = function (n, d, v) { return { label: n, data: d, backgroundColor: css(v), borderRadius: 4, maxBarThickness: 18, categoryPercentage: 0.7, barPercentage: 0.9 }; };
    return new Chart(c, { type: 'bar',
      data: { labels: MONTH, datasets: [series('Income', D.income, '--income'), series('Expenses', D.expenses, '--expense')] },
      options: { responsive: true, maintainAspectRatio: false, animation: false, interaction: { mode: 'index', intersect: false },
        scales: { x: { border: { display: false }, grid: { display: false }, ticks: { color: css('--muted'), maxRotation: 0, autoSkipPadding: 6 } }, y: axis({ beginAtZero: true }) },
        plugins: { legend: { display: false }, tooltip: tip(undefined) } } });
  }
  function draw() {
    drawn.forEach(function (h) { h.destroy(); });
    Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
    drawn = $('canvas[data-chart]').map(function (c) { return c.dataset.chart === 'line' ? line(c) : bars(c); });
  }
  $('[data-range]').forEach(function (b) {
    b.addEventListener('click', function () {
      range = Number(b.dataset.range);
      $('[data-range]').forEach(function (o) { o.setAttribute('aria-pressed', String(o === b)); });
      draw();
    });
  });
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', draw);
  draw();
})();
