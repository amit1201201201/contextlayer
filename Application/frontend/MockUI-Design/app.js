/* =========================================================================
   Lakes — mock behaviour.
   Vanilla JS on purpose: this file exists to prove the LAYOUT and the
   INTERACTION MODEL, and it should stay openable by double-clicking
   index.html with no build step and no server.
   ========================================================================= */
(function () {
  'use strict';

  /* ------------------------------------------------------------- data --- */
  /* Shaped like the real /lakes + /products payloads so the mock and the
     component it is proposing agree on field names. */
  var LAKES = [
    { id:'l01', name:'Human Resources 2.0', key:'org.pwc.human_resources_2_0', status:'active', concepts:286, edges:206, products:6, open:10, owner:'Sneha Raghavan', updated:'2026-08-21T09:12:00', prods:['Employee Master','Employees360','HR 360','HR Core & Payroll','HR Master 360','HR Product 2.0'] },
    { id:'l02', name:'Indirect Tax — GST', key:'org.pwc.tax.indirect_gst', status:'active', concepts:412, edges:658, products:4, open:23, owner:'Abhijit Majumdar', updated:'2026-08-21T07:40:00', prods:['GST Returns','ITC Reconciliation','Notice Tracker','Rate Master'] },
    { id:'l03', name:'Client Onboarding', key:'org.pwc.consulting.client_onboarding', status:'active', concepts:198, edges:341, products:3, open:8, owner:'Pranjal Dureja', updated:'2026-08-20T18:05:00', prods:['KYC Pack','Engagement Letter','Risk Screening'] },
    { id:'l04', name:'Assurance Delivery', key:'org.pwc.assurance.delivery', status:'active', concepts:174, edges:289, products:2, open:31, owner:'Meera Nair', updated:'2026-08-20T15:22:00', prods:['Audit Workpapers','Sampling Engine'] },
    { id:'l05', name:'Procure to Pay', key:'org.pwc.finance.procure_to_pay', status:'active', concepts:156, edges:244, products:3, open:12, owner:'Rohit Bansal', updated:'2026-08-20T11:48:00', prods:['Vendor Master','Invoice Matching','Payment Runs'] },
    { id:'l06', name:'Workforce Planning', key:'org.pwc.human_capital.workforce', status:'active', concepts:143, edges:198, products:2, open:5, owner:'Sneha Raghavan', updated:'2026-08-19T16:30:00', prods:['Capacity Model','Skills Graph'] },
    { id:'l07', name:'Lifecycle Walk 605449c9', key:'org_a.lifecycle_walk_605449c9', status:'active', concepts:107, edges:440, products:1, open:59, owner:'Platform QA', updated:'2026-08-19T14:02:00', prods:['Walk Product 605449c9'] },
    { id:'l08', name:'Regulatory Change', key:'org.pwc.risk.regulatory_change', status:'active', concepts:121, edges:167, products:2, open:44, owner:'Meera Nair', updated:'2026-08-19T09:55:00', prods:['Obligation Register','Impact Assessment'] },
    { id:'l09', name:'Transfer Pricing', key:'org.pwc.tax.transfer_pricing', status:'active', concepts:98, edges:143, products:1, open:6, owner:'Abhijit Majumdar', updated:'2026-08-18T17:11:00', prods:['Benchmarking Set'] },
    { id:'l10', name:'ESG Reporting', key:'org.pwc.consulting.esg_reporting', status:'paused', concepts:87, edges:112, products:1, open:18, owner:'Rohit Bansal', updated:'2026-08-18T12:40:00', prods:['BRSR Pack'] },
    { id:'l11', name:'Lifecycle Walk 8327d004', key:'org_a.lifecycle_walk_8327d004', status:'active', concepts:64, edges:271, products:1, open:37, owner:'Platform QA', updated:'2026-08-17T20:18:00', prods:['Walk Product 8327d004'] },
    { id:'l12', name:'Lifecycle Walk d586a26a', key:'org_a.lifecycle_walk_d586a26a', status:'active', concepts:38, edges:166, products:1, open:22, owner:'Platform QA', updated:'2026-08-17T13:07:00', prods:['Walk Product d586a26a'] },
    { id:'l13', name:'Deals — Due Diligence', key:'org.pwc.deals.due_diligence', status:'active', concepts:0, edges:0, products:0, open:0, owner:'Pranjal Dureja', updated:'2026-08-16T10:25:00', prods:[] },
    { id:'l14', name:'Internal Audit', key:'org.pwc.risk.internal_audit', status:'archived', concepts:0, edges:0, products:0, open:0, owner:'Meera Nair', updated:'2026-07-30T09:00:00', prods:[] }
  ];

  /* ---------------------------------------------------------- helpers --- */
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var $$ = function (s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); };
  var n = function (v) { return v.toLocaleString('en-IN'); };
  var esc = function (s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  };
  var initials = function (name) {
    return name.split(/\s+/).slice(0, 2).map(function (p) { return p[0]; }).join('').toUpperCase();
  };
  /* Relative dates read faster than timestamps in a list you scan. The exact
     value stays available in the title attribute for anyone who needs it. */
  var NOW = new Date('2026-08-22T10:30:00');
  var ago = function (iso) {
    var d = new Date(iso), mins = Math.round((NOW - d) / 60000);
    if (mins < 60) return mins + ' min ago';
    if (mins < 1440) return Math.round(mins / 60) + ' hr ago';
    var days = Math.round(mins / 1440);
    if (days < 30) return days + (days === 1 ? ' day ago' : ' days ago');
    return d.toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric' });
  };
  var exact = function (iso) {
    return new Date(iso).toLocaleString('en-IN', { dateStyle: 'medium', timeStyle: 'short' });
  };
  var statusChip = function (s) {
    var cls = s === 'active' ? 'chip-ok' : s === 'paused' ? 'chip-warn' : 'chip-quiet';
    return '<span class="chip ' + cls + '"><span class="dot"></span>' + esc(s.charAt(0).toUpperCase() + s.slice(1)) + '</span>';
  };

  /* ------------------------------------------------------------ state --- */
  var state = {
    q: '', status: 'all', owner: 'all', sort: 'activity', dir: 'desc',
    view: 'table', selected: Object.create(null), onlyOpen: false, onlyEmpty: false
  };

  function visible() {
    var needle = state.q.trim().toLowerCase();
    var rows = LAKES.filter(function (l) {
      if (state.status !== 'all' && l.status !== state.status) return false;
      if (state.owner === 'me' && l.owner !== 'Pranjal Dureja') return false;
      if (state.owner === 'team' && l.owner === 'Platform QA') return false;
      if (state.onlyOpen && l.open === 0) return false;
      if (state.onlyEmpty && l.concepts > 0) return false;
      if (!needle) return true;
      return (l.name + ' ' + l.key + ' ' + l.owner).toLowerCase().indexOf(needle) > -1;
    });
    var key = state.sort;
    rows.sort(function (a, b) {
      var r;
      if (key === 'name') r = a.name.localeCompare(b.name);
      else if (key === 'status') r = a.status.localeCompare(b.status);
      else if (key === 'owner') r = a.owner.localeCompare(b.owner);
      else if (key === 'activity' || key === 'updated') r = new Date(a.updated) - new Date(b.updated);
      else r = (a[key] || 0) - (b[key] || 0);
      return state.dir === 'asc' ? r : -r;
    });
    return rows;
  }

  /* ------------------------------------------------------------ states --
     Loading, error and first-run are real screens, not afterthoughts, so they
     live in the same render path as the data. `?state=` drives them for
     review; the real component would read them from the fetch. */
  var PAGE_STATE = (function () {
    var m = /[?&]state=(\w+)/.exec(location.search);
    return m ? m[1] : 'ready';
  })();

  function applyStateChrome() {
    var bar = $('#statebar');
    if (/[?&]bare=1/.test(location.search)) { bar.remove(); return; }
    $$('#statebar a').forEach(function (a) {
      a.setAttribute('aria-current', String(a.dataset.state === PAGE_STATE));
    });
  }

  /* The summary band describes data we do not have yet, or could not fetch, or
     that does not exist. Showing 1,884 concepts above a spinner or an error is
     worse than showing nothing. */
  function hideSummaryBands() {
    ['.zone-wash .figures', '.ramp-wrap', '.features', '.toolbar', '#chips', '#bulkbar', '#actionBand'].forEach(function (sel) {
      var el = $(sel); if (el) el.hidden = true;
    });
    $$('.sect').forEach(function (el) { el.hidden = true; });
    var info = $('#pageInfo'); if (info) info.closest('div').hidden = true;
  }

  /* ------------------------------------------------------------ render -- */
  function rowHtml(l) {
    var sel = !!state.selected[l.id];
    return '' +
      '<tr data-id="' + l.id + '"' + (sel ? ' class="is-selected"' : '') + '>' +
        '<td class="pick"><label class="pick-hit"><input class="check row-pick" type="checkbox"' + (sel ? ' checked' : '') +
          ' aria-label="Select ' + esc(l.name) + '" /></label></td>' +
        '<td class="lake"><div class="cell-lake">' +
          '<span class="pgram"><svg width="13" height="13"><use href="#i-lake"/></svg></span>' +
          '<span class="truncate"><a class="name truncate" href="#">' + esc(l.name) + '</a>' +
          '<span class="path mono truncate">' + esc(l.key) + '</span></span>' +
        '</div></td>' +
        '<td class="status">' + statusChip(l.status) + '</td>' +
        '<td class="num" data-label="Concepts">' + (l.concepts ? n(l.concepts) : '<span class="zero">—</span>') + '</td>' +
        '<td class="num edges-cell" data-label="Edges">' + (l.edges ? n(l.edges) : '<span class="zero">—</span>') + '</td>' +
        '<td class="num" data-label="Products">' + (l.products ? l.products : '<span class="zero">—</span>') + '</td>' +
        '<td class="num" data-label="Open">' + (l.open
            ? '<span style="color:var(--o-ink);font-weight:700">' + l.open + '</span>'
            : '<span class="zero">—</span>') + '</td>' +
        '<td class="meta" data-label="Owner"><span class="owner"><span class="av">' + initials(l.owner) +
          '</span><span class="truncate">' + esc(l.owner) + '</span></span></td>' +
        '<td class="meta" data-label="Updated"><span title="' + exact(l.updated) + '">' + ago(l.updated) + '</span></td>' +
        '<td class="go-cell"><svg class="go" width="15" height="15"><use href="#i-chev-r"/></svg></td>' +
      '</tr>';
  }

  function cardHtml(l) {
    var shown = l.prods.slice(0, 3), more = l.prods.length - shown.length;
    return '' +
      '<a class="card" href="#" data-id="' + l.id + '">' +
        '<div class="card-top">' +
          '<span class="pgram" style="width:1.75rem;height:1.75rem"><svg width="15" height="15"><use href="#i-lake"/></svg></span>' +
          '<div style="min-width:0;flex:1">' +
            '<div class="card-title truncate">' + esc(l.name) + '</div>' +
            '<div class="card-path mono truncate">' + esc(l.key) + '</div>' +
          '</div>' +
          statusChip(l.status) +
        '</div>' +
        '<div class="card-figs">' +
          '<div><span class="k">Concepts</span><span class="v fig">' + (l.concepts ? n(l.concepts) : '—') + '</span></div>' +
          '<div><span class="k">Edges</span><span class="v fig">' + (l.edges ? n(l.edges) : '—') + '</span></div>' +
          '<div><span class="k">Products</span><span class="v fig">' + (l.products || '—') + '</span></div>' +
          '<div><span class="k">Open</span><span class="v fig' + (l.open ? ' alert' : '') + '">' + (l.open || '—') + '</span></div>' +
        '</div>' +
        (l.prods.length
          ? '<div class="card-prods">' + shown.map(function (p) {
              return '<span class="chip chip-quiet">' + esc(p) + '</span>';
            }).join('') + (more > 0 ? '<span class="chip chip-quiet">+' + more + '</span>' : '') + '</div>'
          : '<div class="card-prods"><span class="chip chip-quiet">No context products yet</span></div>') +
        '<div class="card-foot">' +
          '<span class="av" style="width:1.25rem;height:1.25rem;display:grid;place-items:center;background:var(--g-100);font-size:.5rem;font-weight:700;color:var(--ink-body)">' + initials(l.owner) + '</span>' +
          '<span class="truncate">' + esc(l.owner) + '</span>' +
          '<span style="margin-left:auto;white-space:nowrap" title="' + exact(l.updated) + '">' + ago(l.updated) + '</span>' +
        '</div>' +
      '</a>';
  }

  /* ---------------------------------------------------------- the ramp ---
     The Value-in-Motion "Domains 2035" device: one band per lake, width by
     concept share, shaded down a six-step orange scale by rank, grey for the
     lakes that hold nothing yet. It answers "is the meaning concentrated or
     spread?" — which no column of numbers answers — and it is a filter. */
  var RAMP = ['#FD5108', '#FF7A33', '#FF9E63', '#FFBC90', '#FFD5BB', '#FFE8D4'];

  /* Spread the six brand stops across however many ranked lakes there are, so
     the descent stays smooth whether the estate holds 6 lakes or 60. Grey is
     never produced here — it is reserved for "holds no concepts". */
  function rampColour(i, count) {
    if (count < 2) return RAMP[0];
    var t = (i / (count - 1)) * (RAMP.length - 1);
    var a = RAMP[Math.floor(t)], b = RAMP[Math.min(RAMP.length - 1, Math.ceil(t))], k = t - Math.floor(t);
    function ch(hex, o) { return parseInt(hex.substr(1 + o * 2, 2), 16); }
    var out = '#';
    for (var c = 0; c < 3; c++) {
      var v = Math.round(ch(a, c) + (ch(b, c) - ch(a, c)) * k);
      out += ('0' + v.toString(16)).slice(-2);
    }
    return out;
  }

  function renderRamp() {
    var ranked = LAKES.filter(function (l) { return l.concepts > 0; })
                      .sort(function (a, b) { return b.concepts - a.concepts; });
    var total = ranked.reduce(function (a, l) { return a + l.concepts; }, 0);
    var empty = LAKES.length - ranked.length;
    var top3 = ranked.slice(0, 3).reduce(function (a, l) { return a + l.concepts; }, 0);

    $('#rampTop3').textContent = total ? Math.round((top3 / total) * 100) + '%' : '—';
    $('#rampEmpty').textContent = empty
      ? empty + ' of ' + LAKES.length + ' lakes hold no concepts yet'
      : 'Every lake holds concepts';

    var el = $('#ramp');
    el.innerHTML = ranked.map(function (l, i) {
      var pct = (l.concepts / total) * 100;
      var fill = rampColour(i, ranked.length);
      return '<button type="button" data-id="' + l.id + '" data-i="' + i + '"' +
             ' style="flex:' + l.concepts + ' 1 0;background:' + fill + ';animation-delay:' + (i * 34) + 'ms"' +
             ' title="' + esc(l.name) + ' — ' + n(l.concepts) + ' concepts (' + pct.toFixed(1) + '%)"' +
             ' aria-label="' + esc(l.name) + ', ' + n(l.concepts) + ' concepts">' +
             (pct > 9 ? '<span>' + Math.round(pct) + '%</span>' : '') + '</button>';
    }).join('') +
    (empty ? '<button type="button" data-empty="1" style="flex:0 0 ' + (empty * 10) + 'px"' +
             ' title="' + empty + ' lakes with no concepts"' +
             ' aria-label="' + empty + ' lakes with no concepts"></button>' : '');

    /* Only wide enough bands can carry their own label without colliding. */
    requestAnimationFrame(function () {
      $$('#ramp button').forEach(function (b) {
        if (b.offsetWidth > 52) b.classList.add('wide');
      });
      el.classList.add('go');
    });

    var legend = $('#rampLegend');
    var restLegend = legend.innerHTML;
    el.addEventListener('mouseleave', function () { legend.innerHTML = restLegend; });
    el.addEventListener('mouseover', function (e) {
      var b = e.target.closest('button'); if (!b) return;
      if (b.dataset.empty) {
        legend.innerHTML = '<span class="sw" style="background:var(--g-200)"></span>' +
          '<span class="nm">' + empty + ' lakes</span> hold no concepts yet';
        return;
      }
      var l = LAKES.filter(function (x) { return x.id === b.dataset.id; })[0];
      var pct = ((l.concepts / total) * 100).toFixed(1);
      legend.innerHTML = '<span class="sw" style="background:' + b.style.background + '"></span>' +
        '<span class="nm">' + esc(l.name) + '</span> · ' + n(l.concepts) + ' concepts · ' +
        pct + '% of the estate · rank ' + (Number(b.dataset.i) + 1) + ' of ' + ranked.length;
    });
    el.addEventListener('click', function (e) {
      var b = e.target.closest('button'); if (!b) return;
      if (b.dataset.empty) { dropFilter('all'); state.onlyEmpty = true; render(); return; }
      var l = LAKES.filter(function (x) { return x.id === b.dataset.id; })[0];
      dropFilter('all'); q.value = l.name; state.q = l.name; qClear.hidden = false; render();
      $('#tableView').scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
  }

  /* ------------------------------------------------------- the features --
     The Value-in-Motion scenario bars: flat tint, small label, enormous
     Helvetica Light figure, first one peach. Four across, on top, with room
     to breathe — the cards on the old page were four to a huddle. */
  /* Three official PwC pictograms exist in the reference capture, so they are
     cycled rather than invented. Hand-drawing a fourth in that grammar and
     calling it PwC's is exactly the kind of near-miss the brand notices. */
  var PICTS = [
    './assets/pict/PwC_pict_growth-economy_rgb_black.svg',
    './assets/pict/PwC_pict_world_rgb_black.svg',
    './assets/pict/PwC_pict_operating-expense_rgb_black.svg'
  ];

  function renderFeatures() {
    var top = LAKES.slice().sort(function (a, b) {
      return new Date(b.updated) - new Date(a.updated);
    }).slice(0, 4);

    $('#features').innerHTML = top.map(function (l, i) {
      var bits = [];
      if (l.products) bits.push(l.products + (l.products === 1 ? ' product' : ' products'));
      if (l.open) bits.push(l.open + ' open');
      if (!bits.length) bits.push('nothing built yet');
      return '<button class="feature' + (i === 0 ? ' lead' : '') + '" type="button" data-id="' + l.id + '">' +
        '<span class="nm truncate">' + esc(l.name) + '</span>' +
        '<span class="v fig">' + (l.concepts ? n(l.concepts) : '0') + '</span>' +
        '<span class="cap">concepts · ' + bits.join(' · ') + '</span>' +
        '<span class="cap path mono truncate">' + esc(l.key) + '</span>' +
        '</button>';
    }).join('');

    $('#featRest').textContent = 'Updated in the last ' +
      Math.max(1, Math.round((NOW - new Date(top[top.length - 1].updated)) / 86400000)) + ' days';

    $('#features').addEventListener('click', function (e) {
      var b = e.target.closest('.feature'); if (!b) return;
      /* Real app: navigate('/lakes/' + b.dataset.id) */
      b.style.background = 'var(--o)';
      setTimeout(function () { b.style.background = ''; }, 200);
    });
  }

  /* Figures count up on first paint. Value in Motion animates its headline
     numbers and the effect is most of why that page feels alive; 620ms is
     long enough to read as motion and short enough not to delay the number. */
  function countUp(el, to) {
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) { el.textContent = n(to); return; }
    var t0 = null, dur = 620;
    function step(ts) {
      if (t0 === null) t0 = ts;
      var k = Math.min(1, (ts - t0) / dur);
      var eased = 1 - Math.pow(1 - k, 3);
      el.textContent = n(Math.round(to * eased));
      if (k < 1) requestAnimationFrame(step);
    }
    requestAnimationFrame(step);
  }

  /* The summary row is DERIVED, never hand-written. A header that says 25 over
     a list of 14 is the single fastest way to lose a reader's trust in every
     other number on the screen. */
  function renderActionBand() {
    var open = LAKES.reduce(function (a, l) { return a + l.open; }, 0);
    var lakes = LAKES.filter(function (l) { return l.open > 0; }).length;
    var band = $('#actionBand');
    band.hidden = open === 0;
    if (open === 0) return;
    $('#actionHd').textContent = n(open) + ' decisions across ' + lakes + ' lakes need a person';
    band.addEventListener('click', function () {
      dropFilter('all');
      state.onlyOpen = true;
      $('#openFilter').classList.add('is-active');
      state.sort = 'open'; state.dir = 'desc'; $('#fSort').value = 'open';
      render();
      $('#tableView').scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
  }

  function renderFigures() {
    var t = LAKES.reduce(function (a, l) {
      a.concepts += l.concepts; a.edges += l.edges; a.products += l.products; a.open += l.open;
      if (!l.concepts) a.empty++;
      if (l.concepts) a.withConcepts++;
      if (l.open) a.lakesWithOpen++;
      return a;
    }, { concepts:0, edges:0, products:0, open:0, empty:0, withConcepts:0, lakesWithOpen:0 });

    var published = 9;   /* stands in for the /products payload */
    var v = {
      lakes: LAKES.length, concepts: t.concepts, edges: t.edges,
      products: t.products, open: t.open
    };
    var caps = {
      lakes: t.empty + ' with no concepts yet',
      concepts: 'Across ' + t.withConcepts + ' lakes',
      edges: (t.concepts ? (t.edges / t.concepts).toFixed(1) : '0') + ' per concept',
      products: published + ' published · ' + (t.products - published) + ' draft',
      open: t.open ? 'In ' + t.lakesWithOpen + ' lakes' : 'Nothing waiting'
    };
    $$('[data-count]').forEach(function (el) { countUp(el, v[el.dataset.count]); });
    $$('[data-cap]').forEach(function (el) { el.textContent = caps[el.dataset.cap]; });
  }

  function render() {
    if (PAGE_STATE !== 'ready') {
      hideSummaryBands();
      $('#tableView').hidden = true;
      $('#gridView').hidden = true;
      $('#emptyView').hidden = true;
      $('#loadingView').hidden = PAGE_STATE !== 'loading';
      $('#errorView').hidden = PAGE_STATE !== 'error';
      $('#firstRunView').hidden = PAGE_STATE !== 'firstrun';
      return;
    }
    var rows = visible();

    $('#tbody').innerHTML = rows.map(rowHtml).join('');
    $('#tbody').classList.add('rise');
    $('#gridView').innerHTML = rows.map(cardHtml).join('');

    var isEmpty = rows.length === 0;
    $('#tableView').hidden = isEmpty || state.view !== 'table';
    $('#gridView').hidden = isEmpty || state.view !== 'grid';
    $('#emptyView').hidden = !isEmpty;

    $('#pageInfo').textContent = 'Showing ' + rows.length + ' of ' + LAKES.length + ' lakes';
    $('#listRest').textContent = rows.length + ' of ' + LAKES.length + ' shown';

    /* Header sort affordance */
    $$('#lakeTable thead th').forEach(function (th) {
      var k = th.getAttribute('data-key');
      if (!k) return;
      var active = (k === state.sort) || (k === 'updated' && state.sort === 'activity');
      if (active) th.setAttribute('aria-sort', state.dir === 'asc' ? 'ascending' : 'descending');
      else th.removeAttribute('aria-sort');
    });

    renderChips();
    syncSelection();
  }

  /* Every active filter states itself, including the two that are only
     reachable from the summary band. */
  function renderChips() {
    var out = [];
    if (state.q.trim()) out.push({ k: 'q', t: 'Search: ' + state.q.trim() });
    if (state.status !== 'all') out.push({ k: 'status', t: 'Status: ' + state.status });
    if (state.owner !== 'all') out.push({ k: 'owner', t: 'Owner: ' + (state.owner === 'me' ? 'me' : 'my team') });
    if (state.onlyOpen) out.push({ k: 'open', t: 'Has open items' });
    if (state.onlyEmpty) out.push({ k: 'empty', t: 'No concepts yet' });

    var box = $('#chips');
    box.hidden = out.length === 0;
    if (!out.length) return;
    box.innerHTML = '<span class="lbl">Filtered by</span>' + out.map(function (c) {
      return '<span class="fchip">' + esc(c.t) +
        '<button type="button" data-k="' + c.k + '" aria-label="Remove filter: ' + esc(c.t) + '">' +
        '<svg width="11" height="11"><use href="#i-x"/></svg></button></span>';
    }).join('') + '<button class="clear-all" type="button" data-k="all">Clear all</button>';
  }

  function dropFilter(k) {
    if (k === 'q' || k === 'all') { state.q = ''; q.value = ''; qClear.hidden = true; }
    if (k === 'status' || k === 'all') { state.status = 'all'; $('#fStatus').value = 'all'; }
    if (k === 'owner' || k === 'all') { state.owner = 'all'; $('#fOwner').value = 'all'; }
    if (k === 'open' || k === 'all') { state.onlyOpen = false; $('#openFilter').classList.remove('is-active'); }
    if (k === 'empty' || k === 'all') { state.onlyEmpty = false; }
    render();
  }

  $('#chips').addEventListener('click', function (e) {
    var b = e.target.closest('button[data-k]');
    if (b) dropFilter(b.dataset.k);
  });

  /* -------------------------------------------------------- selection --- */
  function syncSelection() {
    var ids = visible().map(function (l) { return l.id; });
    var here = ids.filter(function (id) { return state.selected[id]; }).length;
    var total = Object.keys(state.selected).filter(function (k) { return state.selected[k]; }).length;
    var hidden = total - here;

    $('#bulkbar').hidden = total === 0;
    $('#bulkCount').textContent = total;
    $('#bulkHidden').textContent = hidden
      ? '(' + hidden + ' not shown under the current filter)' : '';

    var all = $('#pickAll');
    all.checked = here > 0 && here === ids.length;
    all.indeterminate = here > 0 && here < ids.length;
  }

  /* ------------------------------------------------------------ wiring -- */
  var q = $('#q'), qClear = $('#qClear');
  q.addEventListener('input', function () {
    state.q = q.value;
    qClear.hidden = !q.value;
    render();
  });
  qClear.addEventListener('click', function () {
    q.value = ''; state.q = ''; qClear.hidden = true; q.focus(); render();
  });

  $('#fStatus').addEventListener('change', function (e) { state.status = e.target.value; render(); });
  $('#fOwner').addEventListener('change', function (e) { state.owner = e.target.value; render(); });
  $('#fSort').addEventListener('change', function (e) {
    state.sort = e.target.value;
    state.dir = e.target.value === 'name' ? 'asc' : 'desc';
    render();
  });

  $('#resetFilters').addEventListener('click', function () { dropFilter('all'); });

  /* A figure is a filter. Clicking "Open items" narrows the list to lakes that
     actually have something waiting — which is the only reason to read that
     number in the first place. */
  $('#openFilter').addEventListener('click', function () {
    state.onlyOpen = !state.onlyOpen;
    this.classList.toggle('is-active', state.onlyOpen);
    if (state.onlyOpen) { state.sort = 'open'; state.dir = 'desc'; $('#fSort').value = 'open'; }
    render();
  });

  /* View toggle */
  function setView(v) {
    state.view = v;
    document.body.setAttribute('data-view', v);
    $('#viewTable').setAttribute('aria-pressed', String(v === 'table'));
    $('#viewGrid').setAttribute('aria-pressed', String(v === 'grid'));
    try { localStorage.setItem('helix.lakes.view', v); } catch (e) {}
    render();
  }
  $('#viewTable').addEventListener('click', function () { setView('table'); });
  $('#viewGrid').addEventListener('click', function () { setView('grid'); });

  /* Column sort */
  $$('#lakeTable thead th[data-key]').forEach(function (th) {
    var btn = th.querySelector('button');
    if (!btn) return;
    btn.addEventListener('click', function () {
      var k = th.getAttribute('data-key');
      if (state.sort === k) state.dir = state.dir === 'asc' ? 'desc' : 'asc';
      else { state.sort = k; state.dir = (k === 'name' || k === 'status' || k === 'owner') ? 'asc' : 'desc'; }
      $('#fSort').value = k === 'updated' ? 'activity' : k;
      render();
    });
  });

  /* Row selection + row click. A click on the checkbox must not also open the
     lake, hence the closest() guard. */
  $('#tbody').addEventListener('click', function (e) {
    var tr = e.target.closest('tr');
    if (!tr) return;
    if (e.target.closest('.pick')) {
      var box = tr.querySelector('.row-pick');
      if (e.target !== box) box.checked = !box.checked;
      state.selected[tr.dataset.id] = box.checked;
      tr.classList.toggle('is-selected', box.checked);
      syncSelection();
      return;
    }
    /* Real app: navigate('/lakes/' + id) */
    tr.style.background = 'var(--o-100)';
    setTimeout(function () { tr.style.background = ''; }, 220);
  });

  $('#pickAll').addEventListener('change', function () {
    var on = this.checked;
    visible().forEach(function (l) { state.selected[l.id] = on; });
    render();
  });
  $('#bulkClear').addEventListener('click', function () {
    state.selected = Object.create(null);
    render();
  });

  /* ------------------------------------------------------------- rail --- */
  var railToggle = $('#railToggle');
  railToggle.addEventListener('click', function () {
    var min = document.body.getAttribute('data-rail') === 'min';
    document.body.setAttribute('data-rail', min ? 'full' : 'min');
    this.setAttribute('aria-expanded', String(min));
    this.title = min ? 'Collapse navigation' : 'Expand navigation';
    try { localStorage.setItem('helix.rail', min ? 'full' : 'min'); } catch (e) {}
  });

  function closeMobileNav() { document.body.removeAttribute('data-mobile-nav'); }
  $('#burger').addEventListener('click', function () {
    document.body.setAttribute('data-mobile-nav', 'open');
    var first = $('.rail .nav');
    if (first) first.focus();
  });
  $('#railScrim').addEventListener('click', closeMobileNav);

  /* -------------------------------------------------------- profile ----- */
  var pBtn = $('#profileBtn'), pMenu = $('#profileMenu');
  pBtn.addEventListener('click', function (e) {
    e.stopPropagation();
    var open = pMenu.hidden;
    pMenu.hidden = !open;
    pBtn.setAttribute('aria-expanded', String(open));
  });
  document.addEventListener('click', function (e) {
    if (!pMenu.hidden && !pMenu.contains(e.target)) {
      pMenu.hidden = true;
      pBtn.setAttribute('aria-expanded', 'false');
    }
  });

  /* --------------------------------------------------------- drawer ----- */
  var drawer = $('#drawer'), scrim = $('#scrim'), lastFocus = null, keyTouched = false;
  function openDrawer() {
    /* A cancelled draft is cancelled. Carrying its values into the next open
       is how people create a lake named after the one they abandoned. */
    ['#nlName', '#nlKey', '#nlDesc'].forEach(function (id) { $(id).value = ''; });
    $('#nlScope').selectedIndex = 0; $('#nlOwner').selectedIndex = 0;
    keyTouched = false;
    lastFocus = document.activeElement;
    scrim.hidden = false; drawer.hidden = false;
    requestAnimationFrame(function () { scrim.classList.add('in'); drawer.classList.add('in'); });
    $('#nlName').focus();
    document.body.style.overflow = 'hidden';
  }
  function closeDrawer() {
    scrim.classList.remove('in'); drawer.classList.remove('in');
    document.body.style.overflow = '';
    setTimeout(function () { scrim.hidden = true; drawer.hidden = true; }, 180);
    if (lastFocus) lastFocus.focus();
  }
  $('#newLakeBtn').addEventListener('click', openDrawer);
  $('#drawerClose').addEventListener('click', closeDrawer);
  $('#drawerCancel').addEventListener('click', closeDrawer);
  scrim.addEventListener('click', closeDrawer);

  /* Key becomes a slug of the name until the user edits it themselves. */
  $('#nlKey').addEventListener('input', function () { keyTouched = true; });
  $('#nlName').addEventListener('input', function () {
    if (keyTouched) return;
    $('#nlKey').value = this.value.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '');
  });

  /* Focus trap for the drawer — an enterprise dialog that leaks focus to the
     page behind it is a defect, not a detail. */
  drawer.addEventListener('keydown', function (e) {
    if (e.key !== 'Tab') return;
    var f = $$('button,input,select,textarea,a[href]', drawer).filter(function (el) { return !el.disabled; });
    if (!f.length) return;
    var first = f[0], last = f[f.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  });

  /* ---------------------------------------------------------- keyboard -- */
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') {
      if (!drawer.hidden) closeDrawer();
      else if (!pMenu.hidden) { pMenu.hidden = true; pBtn.setAttribute('aria-expanded', 'false'); }
      else closeMobileNav();
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); q.focus(); q.select(); }
    if (e.key === '/' && document.activeElement === document.body) { e.preventDefault(); q.focus(); }
  });

  /* ---------------------------------------------------------- restore --- */
  try {
    var v = localStorage.getItem('helix.lakes.view');
    if (v === 'grid' || v === 'table') { state.view = v; document.body.setAttribute('data-view', v);
      $('#viewTable').setAttribute('aria-pressed', String(v === 'table'));
      $('#viewGrid').setAttribute('aria-pressed', String(v === 'grid')); }
    var r = localStorage.getItem('helix.rail');
    if (r === 'min') { document.body.setAttribute('data-rail', 'min'); railToggle.setAttribute('aria-expanded', 'false'); }
  } catch (e) {}

  applyStateChrome();
  if (PAGE_STATE === 'ready') { renderFigures(); renderActionBand(); renderRamp(); renderFeatures(); }
  render();
  var retry = $('#retryBtn');
  if (retry) retry.addEventListener('click', function () { location.search = ''; });
})();
