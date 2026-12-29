import { useState, useMemo, useEffect } from 'react';

// 1. Load all JSON files from ../data/ at build time
const allModules = import.meta.glob('../../data/*.json', { eager: true });

// Separate market_feed.json from deep DRHP reports
let marketFeed = { updated_at: null, ipos: [] };
const drhpReports = [];

for (const [path, mod] of Object.entries(allModules)) {
  const data = mod.default || mod;
  if (path.endsWith('market_feed.json')) {
    if (data && Array.isArray(data.ipos)) {
      marketFeed = data;
    }
  } else if (data && data.slug && data.company_name && Array.isArray(data.financials)) {
    drhpReports.push({ ...data, board: data.board || 'Mainboard' });
  }
}

drhpReports.sort((a, b) => new Date(b.extracted_at) - new Date(a.extracted_at));

// Helper to match an NSE market row to a deep DRHP JSON report
const findMatchingDrhp = (marketRow) => {
  if (!marketRow) return null;
  const exact = drhpReports.find((r) => r.slug === marketRow.slug);
  if (exact) return exact;
  // Fallback: match first 2 words of company name
  const prefix = marketRow.slug.split('-').slice(0, 2).join('-');
  if (prefix.length < 4) return null;
  return drhpReports.find((r) => r.slug.startsWith(prefix)) || null;
};

const formatCr = (val) => {
  if (val === null || val === undefined) return '—';
  const sign = val < 0 ? '-' : '';
  return `${sign}₹${Math.abs(val).toLocaleString('en-IN', { maximumFractionDigits: 2 })} Cr`;
};

const formatPrice = (val) => {
  if (val === null || val === undefined) return '—';
  return `₹${Number(val).toLocaleString('en-IN', { maximumFractionDigits: 2 })}`;
};

const sortFinancials = (financials = []) =>
  [...financials].sort((a, b) => a.fiscal_year.localeCompare(b.fiscal_year));

const getLatestFinancial = (financials = []) => sortFinancials(financials).at(-1);

const STATUS_BADGE = {
  Open: 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40',
  Upcoming: 'bg-sky-500/20 text-sky-300 border-sky-500/40',
  Listed: 'bg-slate-800 text-slate-300 border-slate-700',
};

function BrandLogo() {
  return (
    <svg className="w-7 h-7 shrink-0" viewBox="0 0 32 32" fill="none" aria-hidden="true">
      <rect
        width="32"
        height="32"
        rx="8"
        className="fill-emerald-500/15 stroke-emerald-500/40"
        strokeWidth="1.2"
      />
      <circle cx="14" cy="14" r="6.5" className="stroke-emerald-400" strokeWidth="2.4" />
      <path d="M19 19L25 25" className="stroke-emerald-400" strokeWidth="2.4" strokeLinecap="round" />
      <path
        d="M11 16v-2.5M14 16v-4.5M17 16v-1.5"
        className="stroke-emerald-300"
        strokeWidth="1.8"
        strokeLinecap="round"
      />
    </svg>
  );
}

export default function App() {
  const [selectedSlug, setSelectedSlug] = useState(() => {
    const params = new URLSearchParams(window.location.search);
    return params.get('ipo');
  });

  const [activeView, setActiveView] = useState(marketFeed.ipos.length > 0 ? 'market' : 'drhp');
  const [search, setSearch] = useState('');
  const [boardFilter, setBoardFilter] = useState('All');
  const [statusFilter, setStatusFilter] = useState('All');
  const [typeFilter, setTypeFilter] = useState('All');
  const [riskFilter, setRiskFilter] = useState('All');
  const [sortConfig, setSortConfig] = useState({ key: 'fresh_issue', dir: 'desc' });

  // Sync selectedSlug with ?ipo= URL query param without breaking browser Back/Forward
  useEffect(() => {
    const url = new URL(window.location.href);
    const currentParam = url.searchParams.get('ipo');
    if (currentParam === (selectedSlug || null)) return;

    if (selectedSlug) {
      url.searchParams.set('ipo', selectedSlug);
    } else {
      url.searchParams.delete('ipo');
    }
    window.history.pushState({}, '', url);
  }, [selectedSlug]);

  useEffect(() => {
    const onPopState = () => {
      const params = new URLSearchParams(window.location.search);
      setSelectedSlug(params.get('ipo'));
    };
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, []);

  const selectedReport = drhpReports.find((r) => r.slug === selectedSlug);

  // Market & DRHP derived data (must stay above any conditional return)
  const openCount = marketFeed.ipos.filter((i) => i.status === 'Open').length;
  const upcomingCount = marketFeed.ipos.filter((i) => i.status === 'Upcoming').length;
  const listedIpos = marketFeed.ipos.filter((i) => i.status === 'Listed');
  const positiveListings = listedIpos.filter((i) => (i.listing_gain_pct ?? 0) > 0).length;

  const visibleMarketIpos = useMemo(() => {
    return marketFeed.ipos.filter((item) => {
      const matchesSearch =
        item.company_name.toLowerCase().includes(search.toLowerCase()) ||
        (item.symbol || '').toLowerCase().includes(search.toLowerCase());
      const matchesBoard = boardFilter === 'All' || item.board === boardFilter;
      const matchesStatus = statusFilter === 'All' || item.status === statusFilter;
      return matchesSearch && matchesBoard && matchesStatus;
    });
  }, [search, boardFilter, statusFilter]);

  const filingTypes = ['All', ...new Set(drhpReports.map((r) => r.filing_type))];

  const visibleDrhpReports = useMemo(() => {
    const filtered = drhpReports.filter((r) => {
      const matchesSearch = r.company_name.toLowerCase().includes(search.toLowerCase());
      const matchesBoard = boardFilter === 'All' || r.board === boardFilter;
      const matchesType = typeFilter === 'All' || r.filing_type === typeFilter;
      return matchesSearch && matchesBoard && matchesType;
    });

    const getSortValue = (r, key) => {
      const latest = getLatestFinancial(r.financials);
      switch (key) {
        case 'fresh_issue':
          return r.issue_structure.fresh_issue_cr ?? -Infinity;
        case 'revenue':
          return latest?.revenue_cr ?? -Infinity;
        case 'pat':
          return latest?.pat_cr ?? -Infinity;
        case 'litigation':
          return r.litigation.total_amount_involved_cr ?? -Infinity;
        case 'risks':
          return r.top_risk_factors.length;
        default:
          return 0;
      }
    };

    return [...filtered].sort((a, b) => {
      const valA = getSortValue(a, sortConfig.key);
      const valB = getSortValue(b, sortConfig.key);
      return sortConfig.dir === 'desc' ? valB - valA : valA - valB;
    });
  }, [search, boardFilter, typeFilter, sortConfig]);

  const handleSort = (key) => {
    setSortConfig((prev) =>
      prev.key === key
        ? { key, dir: prev.dir === 'desc' ? 'asc' : 'desc' }
        : { key, dir: 'desc' }
    );
  };

  const sortIndicator = (key) => {
    if (sortConfig.key !== key) return ' ↕';
    return sortConfig.dir === 'desc' ? ' ↓' : ' ↑';
  };

  // ---------- DETAIL VIEW (Single DRHP Breakdown) ----------
  if (selectedReport) {
    const sortedFinancials = sortFinancials(selectedReport.financials);
    const latestFin = sortedFinancials.at(-1);
    const categories = ['All', ...new Set(selectedReport.top_risk_factors.map((r) => r.category))];
    const filteredRisks =
      riskFilter === 'All'
        ? selectedReport.top_risk_factors
        : selectedReport.top_risk_factors.filter((r) => r.category === riskFilter);

    return (
      <div className="min-h-screen bg-slate-950 text-slate-100 font-sans">
        <header className="border-b border-slate-800 bg-slate-900/70 backdrop-blur sticky top-0 z-10">
          <div className="max-w-5xl mx-auto px-6 py-4 flex items-center justify-between gap-4">
            <button
              onClick={() => {
                setSelectedSlug(null);
                setRiskFilter('All');
              }}
              className="text-sm text-emerald-400 hover:text-emerald-300 font-medium cursor-pointer"
            >
              ← Back to IPO Terminal
            </button>
            <span className="text-xs px-2 py-0.5 rounded bg-slate-800 text-slate-400 border border-slate-700">
              Factual Filing Parser · No Advice
            </span>
          </div>
        </header>

        <main className="max-w-5xl mx-auto px-6 py-8 space-y-8">
          <div>
            <div className="flex items-center gap-2 mb-2">
              <span className="text-xs font-semibold uppercase tracking-wider px-2.5 py-0.5 rounded bg-emerald-500/15 text-emerald-400 border border-emerald-500/30">
                {selectedReport.filing_type}
              </span>
              <span className="text-xs font-medium px-2 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700">
                {selectedReport.board}
              </span>
              <span className="text-xs text-slate-400 ml-1">
                Extracted{' '}
                {new Date(selectedReport.extracted_at).toLocaleDateString('en-IN', {
                  dateStyle: 'medium',
                })}
              </span>
            </div>
            <h1 className="text-2xl sm:text-3xl font-bold text-white">
              {selectedReport.company_name}
            </h1>
          </div>

          <section className="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div className="bg-slate-900 border border-slate-800 rounded-xl p-5">
              <div className="flex justify-between items-center text-xs text-slate-400 mb-1">
                <span>Issue Structure</span>
                <span className="text-slate-500">Pg {selectedReport.issue_structure.source_page}</span>
              </div>
              <div className="text-xl font-bold text-white">
                {formatCr(selectedReport.issue_structure.fresh_issue_cr)}{' '}
                <span className="text-xs font-normal text-slate-400">Fresh</span>
              </div>
              <div className="text-sm text-slate-400 mt-1">
                OFS:{' '}
                {selectedReport.issue_structure.ofs_cr
                  ? formatCr(selectedReport.issue_structure.ofs_cr)
                  : selectedReport.issue_structure.ofs_shares
                  ? `${(selectedReport.issue_structure.ofs_shares / 1e7).toFixed(2)} Cr Shares`
                  : 'TBA'}
              </div>
            </div>

            <div className="bg-slate-900 border border-slate-800 rounded-xl p-5">
              <div className="flex justify-between items-center text-xs text-slate-400 mb-1">
                <span>Latest Financials ({latestFin?.fiscal_year ?? 'N/A'})</span>
                <span className="text-slate-500">Pg {latestFin?.source_page ?? '-'}</span>
              </div>
              <div className="text-xl font-bold text-white">{formatCr(latestFin?.revenue_cr)}</div>
              <div
                className={`text-sm mt-1 ${
                  latestFin?.pat_cr < 0 ? 'text-rose-400' : 'text-emerald-400'
                }`}
              >
                PAT: {formatCr(latestFin?.pat_cr)}
              </div>
            </div>

            <div className="bg-slate-900 border border-slate-800 rounded-xl p-5">
              <div className="flex justify-between items-center text-xs text-slate-400 mb-1">
                <span>Disclosed Litigation</span>
                <span className="text-slate-500">Pg {selectedReport.litigation.source_page}</span>
              </div>
              <div className="text-xl font-bold text-amber-400">
                {formatCr(selectedReport.litigation.total_amount_involved_cr)}
              </div>
              <div className="text-sm text-slate-400 mt-1">
                {selectedReport.litigation.company_cases_count ?? 0} Company ·{' '}
                {selectedReport.litigation.subsidiary_cases_count ?? 0} Subsidiary cases
              </div>
            </div>
          </section>

          <section className="bg-slate-900 border border-slate-800 rounded-xl overflow-hidden">
            <div className="px-5 py-4 border-b border-slate-800 flex justify-between items-center">
              <h2 className="font-semibold text-white">Restated Consolidated Financials</h2>
              <span className="text-xs text-slate-400">Figures in INR Crores</span>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-sm text-left">
                <thead className="bg-slate-950/50 text-slate-400 text-xs uppercase">
                  <tr>
                    <th className="px-5 py-3">Fiscal Year</th>
                    <th className="px-5 py-3">Total Income / Revenue</th>
                    <th className="px-5 py-3">Profit After Tax (PAT)</th>
                    <th className="px-5 py-3 text-right">Citation</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800">
                  {sortedFinancials.map((f) => (
                    <tr key={f.fiscal_year} className="hover:bg-slate-800/40">
                      <td className="px-5 py-3 font-medium text-white">{f.fiscal_year}</td>
                      <td className="px-5 py-3">{formatCr(f.revenue_cr)}</td>
                      <td
                        className={`px-5 py-3 font-medium ${
                          f.pat_cr < 0 ? 'text-rose-400' : 'text-emerald-400'
                        }`}
                      >
                        {formatCr(f.pat_cr)}
                      </td>
                      <td className="px-5 py-3 text-right text-xs text-slate-400">
                        Page {f.source_page}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <section className="bg-slate-900 border border-slate-800 rounded-xl p-5">
            <div className="flex justify-between items-center mb-3">
              <h2 className="font-semibold text-white">Objects of the Fresh Issue</h2>
              <span className="text-xs text-slate-400">
                Page {selectedReport.issue_structure.source_page}
              </span>
            </div>
            <ul className="space-y-2 text-sm text-slate-300 list-disc list-inside">
              {selectedReport.issue_structure.objects_summary.map((item, idx) => (
                <li key={idx}>{item}</li>
              ))}
            </ul>
          </section>

          <section className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h2 className="text-lg font-semibold text-white">
                Risk Factors Disclosed in Filing ({filteredRisks.length})
              </h2>
              <div className="flex flex-wrap gap-2">
                {categories.map((cat) => (
                  <button
                    key={cat}
                    onClick={() => setRiskFilter(cat)}
                    className={`text-xs px-3 py-1 rounded-full border transition cursor-pointer ${
                      riskFilter === cat
                        ? 'bg-emerald-500/20 border-emerald-500 text-emerald-300'
                        : 'bg-slate-900 border-slate-700 text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    {cat}
                  </button>
                ))}
              </div>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {filteredRisks.map((risk, idx) => (
                <div key={idx} className="bg-slate-900 border border-slate-800 rounded-xl p-5">
                  <div className="flex items-center justify-between gap-2 mb-2">
                    <span className="text-xs font-medium px-2 py-0.5 rounded bg-slate-800 text-amber-300">
                      {risk.category}
                    </span>
                    <span className="text-xs text-slate-500">Page {risk.source_page}</span>
                  </div>
                  <h3 className="font-semibold text-white text-sm mb-2">{risk.headline}</h3>
                  <p className="text-xs text-slate-400 leading-relaxed">{risk.detail}</p>
                </div>
              ))}
            </div>
          </section>

          <footer className="border-t border-slate-800 pt-6 pb-10 text-xs text-slate-500 text-center">
            {selectedReport.disclaimer}
          </footer>
        </main>
      </div>
    );
  }

  // ---------- HOME VIEW: MARKET FEED + DRHP SCANNER ----------
  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 font-sans">
      <header className="border-b border-slate-800 bg-slate-900/70 backdrop-blur sticky top-0 z-10">
        <div className="max-w-6xl mx-auto px-6 py-4 flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-2.5">
            <BrandLogo />
            <span className="text-lg font-bold tracking-tight text-emerald-400">DRHP Lens</span>
            <span className="text-xs px-2 py-0.5 rounded bg-slate-800 text-slate-400 border border-slate-700">
              Mainboard &amp; SME IPO Terminal
            </span>
          </div>
          <div className="flex items-center gap-2 bg-slate-950 p-1 rounded-lg border border-slate-800">
            <button
              onClick={() => setActiveView('market')}
              className={`text-xs font-medium px-3 py-1.5 rounded-md transition cursor-pointer ${
                activeView === 'market'
                  ? 'bg-emerald-500 text-slate-950'
                  : 'text-slate-400 hover:text-white'
              }`}
            >
              Live &amp; Listed ({marketFeed.ipos.length})
            </button>
            <button
              onClick={() => setActiveView('drhp')}
              className={`text-xs font-medium px-3 py-1.5 rounded-md transition cursor-pointer ${
                activeView === 'drhp'
                  ? 'bg-emerald-500 text-slate-950'
                  : 'text-slate-400 hover:text-white'
              }`}
            >
              Deep DRHP Filings ({drhpReports.length})
            </button>
          </div>
        </div>
      </header>

      <main className="max-w-6xl mx-auto px-6 py-8 space-y-6">
        {/* Market Snapshot Strip */}
        <section className="space-y-4">
          <div className="flex flex-wrap items-end justify-between gap-2">
            <div>
              <h1 className="text-2xl sm:text-3xl font-bold text-white">
                {activeView === 'market'
                  ? 'Active, Upcoming & Recent IPOs'
                  : 'SEBI DRHP & RHP Risk Scanner'}
              </h1>
              <p className="text-sm text-slate-400 mt-1">
                {activeView === 'market'
                  ? 'Track live Mainboard & SME issues, listing-day gains, and jump straight into page-cited DRHP breakdowns.'
                  : 'Skip 700-page PDFs. Compare restated financials, OFS structure, litigation, and page-cited risk factors.'}
              </p>
            </div>
            {marketFeed.updated_at && (
              <span className="text-xs text-slate-500">
                NSE Synced:{' '}
                {new Date(marketFeed.updated_at).toLocaleString('en-IN', {
                  dateStyle: 'medium',
                  timeStyle: 'short',
                })}
              </span>
            )}
          </div>

          <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
            <div className="bg-slate-900 border border-slate-800 rounded-xl p-4">
              <div className="text-xs text-slate-400">Open Now</div>
              <div className="text-xl font-bold text-emerald-400 mt-1">{openCount}</div>
            </div>
            <div className="bg-slate-900 border border-slate-800 rounded-xl p-4">
              <div className="text-xs text-slate-400">Upcoming</div>
              <div className="text-xl font-bold text-sky-400 mt-1">{upcomingCount}</div>
            </div>
            <div className="bg-slate-900 border border-slate-800 rounded-xl p-4">
              <div className="text-xs text-slate-400">Recent Listings Positive</div>
              <div className="text-xl font-bold text-white mt-1">
                {positiveListings} / {listedIpos.length}
              </div>
            </div>
            <div className="bg-slate-900 border border-slate-800 rounded-xl p-4">
              <div className="text-xs text-slate-400">Deep DRHP Reports</div>
              <div className="text-xl font-bold text-amber-400 mt-1">{drhpReports.length}</div>
            </div>
          </div>
        </section>

        {/* Filter Bar */}
        <section className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            {/* Board Toggle */}
            <div className="flex items-center gap-1 bg-slate-900 p-1 rounded-lg border border-slate-800">
              {['All', 'Mainboard', 'SME'].map((board) => (
                <button
                  key={board}
                  onClick={() => setBoardFilter(board)}
                  className={`text-xs font-medium px-3 py-1.5 rounded-md transition cursor-pointer ${
                    boardFilter === board
                      ? 'bg-emerald-500 text-slate-950'
                      : 'text-slate-400 hover:text-white'
                  }`}
                >
                  {board}
                </button>
              ))}
            </div>

            {/* Status Filter (Market View) or Filing Type Filter (DRHP View) */}
            {activeView === 'market' ? (
              <div className="flex items-center gap-1.5">
                {['All', 'Open', 'Upcoming', 'Listed'].map((st) => (
                  <button
                    key={st}
                    onClick={() => setStatusFilter(st)}
                    className={`text-xs px-3 py-1.5 rounded-lg border transition cursor-pointer ${
                      statusFilter === st
                        ? 'bg-emerald-500/20 border-emerald-500 text-emerald-300'
                        : 'bg-slate-900 border-slate-700 text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    {st}
                  </button>
                ))}
              </div>
            ) : (
              <div className="flex items-center gap-1.5">
                {filingTypes.map((t) => (
                  <button
                    key={t}
                    onClick={() => setTypeFilter(t)}
                    className={`text-xs px-3 py-1.5 rounded-lg border transition cursor-pointer ${
                      typeFilter === t
                        ? 'bg-emerald-500/20 border-emerald-500 text-emerald-300'
                        : 'bg-slate-900 border-slate-700 text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    {t}
                  </button>
                ))}
              </div>
            )}
          </div>

          <input
            type="text"
            placeholder="Search company or symbol..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="bg-slate-900 border border-slate-700 text-sm rounded-lg px-3 py-1.5 text-slate-100 placeholder-slate-500 focus:outline-none focus:border-emerald-500"
          />
        </section>

        {/* VIEW 1: LIVE, UPCOMING & RECENTLY LISTED TABLE */}
        {activeView === 'market' ? (
          <section className="bg-slate-900 border border-slate-800 rounded-xl overflow-hidden">
            <div className="overflow-x-auto">
              <table className="w-full text-sm text-left whitespace-nowrap">
                <thead className="bg-slate-950/70 text-slate-400 text-xs uppercase border-b border-slate-800">
                  <tr>
                    <th className="px-5 py-3.5">Company</th>
                    <th className="px-4 py-3.5">Status</th>
                    <th className="px-4 py-3.5">Dates</th>
                    <th className="px-4 py-3.5">Issue Price</th>
                    <th className="px-4 py-3.5">Subscription</th>
                    <th className="px-4 py-3.5">Listing Price</th>
                    <th className="px-4 py-3.5">Listing Gain</th>
                    <th className="px-5 py-3.5 text-right">DRHP Lens</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/80">
                  {visibleMarketIpos.length === 0 ? (
                    <tr>
                      <td colSpan={8} className="px-5 py-10 text-center text-slate-400">
                        {marketFeed.ipos.length === 0
                          ? 'Run python -m pipeline.exchange_ipo_sync to load live NSE IPOs.'
                          : 'No IPOs match your filter.'}
                      </td>
                    </tr>
                  ) : (
                    visibleMarketIpos.map((item, idx) => {
                      const matchedDrhp = findMatchingDrhp(item);
                      const gain = item.listing_gain_pct;
                      return (
                        <tr
                          key={`${item.slug}-${idx}`}
                          onClick={() => matchedDrhp && setSelectedSlug(matchedDrhp.slug)}
                          className={`transition ${
                            matchedDrhp ? 'hover:bg-slate-800/50 cursor-pointer' : 'hover:bg-slate-900/60'
                          }`}
                        >
                          <td className="px-5 py-4">
                            <div className="font-semibold text-white">{item.company_name}</div>
                            <div className="flex items-center gap-2 mt-1">
                              <span className="text-[11px] px-1.5 py-0.5 rounded bg-slate-800 text-slate-300">
                                {item.board}
                              </span>
                              {item.symbol && (
                                <span className="text-[11px] text-slate-500 font-mono">
                                  {item.symbol}
                                </span>
                              )}
                            </div>
                          </td>
                          <td className="px-4 py-4">
                            <span
                              className={`text-xs font-medium px-2 py-0.5 rounded border ${
                                STATUS_BADGE[item.status] || STATUS_BADGE.Listed
                              }`}
                            >
                              {item.status}
                            </span>
                          </td>
                          <td className="px-4 py-4 text-xs text-slate-300">
                            {item.status === 'Listed'
                              ? item.listing_date || item.close_date || '—'
                              : item.open_date && item.close_date
                              ? `${item.open_date} – ${item.close_date}`
                              : item.open_date || 'TBA'}
                          </td>
                          <td className="px-4 py-4 font-medium text-slate-200">
                            {item.issue_price ? formatPrice(item.issue_price) : item.price_band || 'TBA'}
                          </td>
                          <td className="px-4 py-4">
                            {item.subscription?.total !== null && item.subscription?.total !== undefined ? (
                              <div>
                                <div
                                  className={`font-semibold ${
                                    item.subscription.total >= 1 ? 'text-emerald-400' : 'text-amber-300'
                                  }`}
                                >
                                  {item.subscription.total.toFixed(2)}x
                                </div>
                                <div className="text-[11px] text-slate-400 mt-0.5">
                                  QIB {item.subscription.qib !== null ? `${item.subscription.qib}x` : '—'} · NII{' '}
                                  {item.subscription.nii !== null ? `${item.subscription.nii}x` : '—'} · RII{' '}
                                  {item.subscription.retail !== null ? `${item.subscription.retail}x` : '—'}
                                </div>
                              </div>
                            ) : (
                              <span className="text-slate-500">—</span>
                            )}
                          </td>
                          <td className="px-4 py-4 font-medium text-slate-200">
                            {formatPrice(item.listing_price)}
                          </td>
                          <td className="px-4 py-4 font-semibold">
                            {gain === null || gain === undefined ? (
                              <span className="text-slate-500 font-normal">—</span>
                            ) : (
                              <span className={gain >= 0 ? 'text-emerald-400' : 'text-rose-400'}>
                                {gain > 0 ? '+' : ''}
                                {gain.toFixed(2)}%
                              </span>
                            )}
                          </td>
                          <td className="px-5 py-4 text-right">
                            {matchedDrhp ? (
                              <span className="text-xs font-medium px-2.5 py-1 rounded bg-emerald-500/15 text-emerald-400 border border-emerald-500/30">
                                Inspect DRHP →
                              </span>
                            ) : (
                              <span className="text-xs text-slate-600">—</span>
                            )}
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </section>
        ) : (
          /* VIEW 2: DEEP DRHP SCANNER TABLE */
          <section className="bg-slate-900 border border-slate-800 rounded-xl overflow-hidden">
            <div className="overflow-x-auto">
              <table className="w-full text-sm text-left whitespace-nowrap">
                <thead className="bg-slate-950/70 text-slate-400 text-xs uppercase border-b border-slate-800">
                  <tr>
                    <th className="px-5 py-3.5">Company / Filing</th>
                    <th
                      onClick={() => handleSort('fresh_issue')}
                      className="px-4 py-3.5 cursor-pointer hover:text-white select-none"
                    >
                      Fresh Issue{sortIndicator('fresh_issue')}
                    </th>
                    <th
                      onClick={() => handleSort('revenue')}
                      className="px-4 py-3.5 cursor-pointer hover:text-white select-none"
                    >
                      Latest Revenue{sortIndicator('revenue')}
                    </th>
                    <th
                      onClick={() => handleSort('pat')}
                      className="px-4 py-3.5 cursor-pointer hover:text-white select-none"
                    >
                      Latest PAT{sortIndicator('pat')}
                    </th>
                    <th
                      onClick={() => handleSort('litigation')}
                      className="px-4 py-3.5 cursor-pointer hover:text-white select-none"
                    >
                      Litigation{sortIndicator('litigation')}
                    </th>
                    <th
                      onClick={() => handleSort('risks')}
                      className="px-4 py-3.5 cursor-pointer hover:text-white select-none"
                    >
                      Risks{sortIndicator('risks')}
                    </th>
                    <th className="px-5 py-3.5 text-right">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/80">
                  {visibleDrhpReports.length === 0 ? (
                    <tr>
                      <td colSpan={7} className="px-5 py-10 text-center text-slate-400">
                        No DRHP filings match your filter.
                      </td>
                    </tr>
                  ) : (
                    visibleDrhpReports.map((r) => {
                      const latest = getLatestFinancial(r.financials);
                      const isLoss = (latest?.pat_cr ?? 0) < 0;
                      return (
                        <tr
                          key={r.slug}
                          onClick={() => setSelectedSlug(r.slug)}
                          className="hover:bg-slate-800/50 cursor-pointer transition"
                        >
                          <td className="px-5 py-4">
                            <div className="font-semibold text-white">{r.company_name}</div>
                            <div className="flex items-center gap-2 mt-1">
                              <span className="text-[11px] font-semibold px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-400">
                                {r.filing_type}
                              </span>
                              <span className="text-[11px] px-1.5 py-0.5 rounded bg-slate-800 text-slate-400">
                                {r.board}
                              </span>
                              {r.issue_structure.ofs_shares && (
                                <span className="text-[11px] text-slate-500">
                                  + {(r.issue_structure.ofs_shares / 1e7).toFixed(2)} Cr OFS
                                </span>
                              )}
                            </div>
                          </td>
                          <td className="px-4 py-4 font-medium text-slate-200">
                            {formatCr(r.issue_structure.fresh_issue_cr)}
                          </td>
                          <td className="px-4 py-4 text-slate-200">
                            <div>{formatCr(latest?.revenue_cr)}</div>
                            <div className="text-[11px] text-slate-500">{latest?.fiscal_year}</div>
                          </td>
                          <td
                            className={`px-4 py-4 font-semibold ${
                              isLoss ? 'text-rose-400' : 'text-emerald-400'
                            }`}
                          >
                            <div>{formatCr(latest?.pat_cr)}</div>
                            <div className="text-[11px] font-normal text-slate-500">
                              {latest?.fiscal_year}
                            </div>
                          </td>
                          <td className="px-4 py-4 font-medium text-amber-400">
                            <div>{formatCr(r.litigation.total_amount_involved_cr)}</div>
                            <div className="text-[11px] font-normal text-slate-500">
                              {(r.litigation.company_cases_count ?? 0) +
                                (r.litigation.subsidiary_cases_count ?? 0)}{' '}
                              cases
                            </div>
                          </td>
                          <td className="px-4 py-4 text-slate-300">
                            {r.top_risk_factors.length} cited
                          </td>
                          <td className="px-5 py-4 text-right">
                            <span className="text-xs font-medium text-emerald-400 hover:text-emerald-300">
                              Inspect →
                            </span>
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </section>
        )}

        <footer className="text-xs text-slate-500 text-center pt-4 pb-8">
          Automated factual extraction from public SEBI &amp; Exchange filings for informational
          purposes only. Not SEBI-registered investment advice.
        </footer>
      </main>
    </div>
  );
}