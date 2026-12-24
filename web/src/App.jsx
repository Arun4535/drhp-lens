import { useState } from 'react';

// Auto-loads every validated IPO JSON from ../data/ at build time
const modules = import.meta.glob('../../data/*.json', { eager: true });
const reports = Object.values(modules)
  .map((mod) => mod.default || mod)
  .filter((r) => r && r.slug && r.company_name)
  .sort((a, b) => new Date(b.extracted_at) - new Date(a.extracted_at));

const formatCr = (val) => {
  if (val === null || val === undefined) return 'N/A';
  const sign = val < 0 ? '-' : '';
  return `${sign}₹${Math.abs(val).toLocaleString('en-IN', { maximumFractionDigits: 2 })} Cr`;
};

const sortFinancials = (financials = []) =>
  [...financials].sort((a, b) => a.fiscal_year.localeCompare(b.fiscal_year));

const getLatestFinancial = (financials = []) => sortFinancials(financials).at(-1);

export default function App() {
  const [selectedSlug, setSelectedSlug] = useState(null);
  const [search, setSearch] = useState('');
  const [typeFilter, setTypeFilter] = useState('All');
  const [riskFilter, setRiskFilter] = useState('All');

  const selectedReport = reports.find((r) => r.slug === selectedSlug);

  // ---------- DETAIL VIEW (Single IPO) ----------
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
              ← All Upcoming IPOs ({reports.length})
            </button>
            <span className="text-xs px-2 py-0.5 rounded bg-slate-800 text-slate-400 border border-slate-700">
              Factual Filing Parser · No Advice
            </span>
          </div>
        </header>

        <main className="max-w-5xl mx-auto px-6 py-8 space-y-8">
          <div>
            <div className="flex items-center gap-3 mb-2">
              <span className="text-xs font-semibold uppercase tracking-wider px-2.5 py-0.5 rounded bg-emerald-500/15 text-emerald-400 border border-emerald-500/30">
                {selectedReport.filing_type}
              </span>
              <span className="text-xs text-slate-400">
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

  // ---------- DIRECTORY VIEW (All Upcoming IPOs) ----------
  const filingTypes = ['All', ...new Set(reports.map((r) => r.filing_type))];
  const visibleReports = reports.filter((r) => {
    const matchesSearch = r.company_name.toLowerCase().includes(search.toLowerCase());
    const matchesType = typeFilter === 'All' || r.filing_type === typeFilter;
    return matchesSearch && matchesType;
  });

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 font-sans">
      <header className="border-b border-slate-800 bg-slate-900/70 backdrop-blur sticky top-0 z-10">
        <div className="max-w-6xl mx-auto px-6 py-4 flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <span className="text-lg font-bold tracking-tight text-emerald-400">DRHP Lens</span>
            <span className="text-xs px-2 py-0.5 rounded bg-slate-800 text-slate-400 border border-slate-700">
              {reports.length} SEBI Filings Indexed
            </span>
          </div>
          <span className="text-xs text-slate-400">
            Factual Extraction · Not SEBI-Registered Advice
          </span>
        </div>
      </header>

      <main className="max-w-6xl mx-auto px-6 py-8 space-y-6">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div>
            <h1 className="text-2xl font-bold text-white">Upcoming Indian IPOs</h1>
            <p className="text-sm text-slate-400 mt-1">
              Click any filing to inspect page-cited financials, OFS split, litigation, and risk
              factors.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <input
              type="text"
              placeholder="Search company..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              className="bg-slate-900 border border-slate-700 text-sm rounded-lg px-3 py-1.5 text-slate-100 placeholder-slate-500 focus:outline-none focus:border-emerald-500"
            />
            <div className="flex gap-1.5">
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
          </div>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-5">
          {visibleReports.map((r) => {
            const latest = getLatestFinancial(r.financials);
            return (
              <div
                key={r.slug}
                onClick={() => setSelectedSlug(r.slug)}
                className="bg-slate-900 border border-slate-800 hover:border-emerald-500/60 rounded-xl p-5 cursor-pointer transition flex flex-col justify-between gap-4"
              >
                <div>
                  <div className="flex items-center justify-between gap-2 mb-2">
                    <span className="text-xs font-semibold px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-400 border border-emerald-500/30">
                      {r.filing_type}
                    </span>
                    <span className="text-xs text-slate-500">
                      {r.top_risk_factors.length} Risks Cited
                    </span>
                  </div>
                  <h2 className="font-semibold text-white text-base leading-snug">
                    {r.company_name}
                  </h2>
                </div>

                <div className="grid grid-cols-2 gap-3 pt-3 border-t border-slate-800 text-xs">
                  <div>
                    <div className="text-slate-500">Fresh Issue</div>
                    <div className="text-slate-200 font-medium mt-0.5">
                      {formatCr(r.issue_structure.fresh_issue_cr)}
                    </div>
                  </div>
                  <div>
                    <div className="text-slate-500">Litigation</div>
                    <div className="text-amber-400 font-medium mt-0.5">
                      {formatCr(r.litigation.total_amount_involved_cr)}
                    </div>
                  </div>
                  <div>
                    <div className="text-slate-500">Revenue ({latest?.fiscal_year ?? 'N/A'})</div>
                    <div className="text-slate-200 font-medium mt-0.5">
                      {formatCr(latest?.revenue_cr)}
                    </div>
                  </div>
                  <div>
                    <div className="text-slate-500">PAT ({latest?.fiscal_year ?? 'N/A'})</div>
                    <div
                      className={`font-medium mt-0.5 ${
                        latest?.pat_cr < 0 ? 'text-rose-400' : 'text-emerald-400'
                      }`}
                    >
                      {formatCr(latest?.pat_cr)}
                    </div>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      </main>
    </div>
  );
}