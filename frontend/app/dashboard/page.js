'use client';

import Link from 'next/link';
import { useEffect, useMemo, useState } from 'react';
import { canAccess } from '../../lib/permissions';
import { getDashboard, fetchFinancialStatements, fetchManagementReport } from '../../lib/api';
import { businessDateISO } from '../../lib/businessDate';
import { ownerIndicators } from '../../lib/ownerIndicators';
import { useAppShell } from '../../components/app-shell/AppShellContext';
import './dashboard.css';

function currency(value, decimals = 0) {
  return `₱${Number(value || 0).toLocaleString('en-PH', { minimumFractionDigits: decimals, maximumFractionDigits: decimals })}`;
}

function plain(value) {
  if (value === null || typeof value === 'undefined') return '—';
  if (typeof value === 'number') return Number(value).toLocaleString('en-PH');
  return String(value);
}

function percent(value) {
  return `${Number(value || 0).toLocaleString('en-PH', { maximumFractionDigits: 1 })}%`;
}

function delta(current, previous, kind = 'number') {
  const change = Number(current || 0) - Number(previous || 0);
  if (!Number.isFinite(change) || Math.abs(change) < 0.05) return 'No change vs last month';
  const sign = change > 0 ? '+' : '';
  if (kind === 'percent') return `${sign}${change.toFixed(1)} pp vs last month`;
  if (kind === 'currency') return `${sign}${currency(change)} vs last month`;
  return `${sign}${change.toFixed(1)} vs last month`;
}

function TrendChart({ rows = [] }) {
  const width = 720;
  const height = 220;
  const pad = 24;
  const values = rows.map((row) => Number(row.occupancy_rate || 0));
  const max = Math.max(100, ...values, 1);
  const points = values.map((value, index) => {
    const x = pad + (index * (width - pad * 2)) / Math.max(1, values.length - 1);
    const y = height - pad - (value / max) * (height - pad * 2);
    return `${x},${y}`;
  }).join(' ');
  return (
    <div className="hotel-trend-chart">
      <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label="Monthly occupancy trend">
        {[0, 25, 50, 75, 100].map((tick) => {
          const y = height - pad - (tick / max) * (height - pad * 2);
          return <g key={tick}><line x1={pad} x2={width - pad} y1={y} y2={y} className="chart-grid" /><text x="2" y={y + 4} className="chart-axis">{tick}%</text></g>;
        })}
        <polyline points={points} className="chart-line" />
        {values.map((value, index) => {
          const [x, y] = points.split(' ')[index].split(',');
          return <circle key={rows[index]?.key || index} cx={x} cy={y} r="4" className="chart-dot"><title>{rows[index]?.label}: {percent(value)}</title></circle>;
        })}
      </svg>
      <div className="hotel-trend-labels">{rows.map((row, index) => <span key={row.key}>{index % 2 === 0 || index === rows.length - 1 ? String(row.label || '').split(' ')[0] : ''}</span>)}</div>
    </div>
  );
}

function RevenueBars({ rows = [] }) {
  const recent = rows.slice(-6);
  const max = Math.max(...recent.map((row) => Number(row.room_revenue || 0)), 1);
  return (
    <div className="revenue-bars" role="img" aria-label="Room revenue for the last six months">
      {recent.map((row) => (
        <div className="revenue-bar-column" key={row.key}>
          <div className="revenue-bar-value">{currency(row.room_revenue)}</div>
          <div className="revenue-bar-track"><div className="revenue-bar-fill" style={{ height: `${Math.max(4, Number(row.room_revenue || 0) / max * 100)}%` }} /></div>
          <span>{String(row.label || '').split(' ')[0]}</span>
        </div>
      ))}
    </div>
  );
}

function firstName(user) {
  const raw = String(user?.full_name || user?.username || 'User').trim();
  return raw.split(/\s+/)[0] || 'User';
}

function timeGreeting() {
  const hour = new Date().getHours();
  if (hour < 12) return 'Good morning';
  if (hour < 18) return 'Good afternoon';
  return 'Good evening';
}

function movementRows(commandCenter, activeTab) {
  if (activeTab === 'departures') return commandCenter.departures || [];
  if (activeTab === 'in_house') return commandCenter.in_house || [];
  return commandCenter.arrivals || [];
}

function DashboardTable({ card }) {
  return (
    <section className="dashboard-panel dashboard-secondary-panel">
      <div className="dashboard-panel-head">
        <div>
          <h2>{card.label}</h2>
          {!!card.description && <p>{card.description}</p>}
        </div>
      </div>
      <div className="dashboard-widget-table">
        <table className="table dense-table">
          <thead><tr>{(card.columns || []).map((column) => <th key={`${card.key}-${column}`}>{String(column).replaceAll('_', ' ')}</th>)}</tr></thead>
          <tbody>
            {(card.rows || []).map((row, index) => (
              <tr key={`${card.key}-${index}`}>
                {(card.columns || []).map((column) => <td key={`${card.key}-${index}-${column}`}>{plain(row?.[column])}</td>)}
              </tr>
            ))}
            {!(card.rows || []).length && <tr><td colSpan={(card.columns || []).length || 1} className="muted">No records in this view.</td></tr>}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function OwnerOverview({ summary, canViewCash }) {
  const [results,setResults] = useState({ statements:null, management:null, loading:true });
  useEffect(() => {
    let active = true;
    const endDate = businessDateISO(), startDate = `${endDate.slice(0,7)}-01`;
    // Both endpoints already enforce reports.view. Keep failures independent.
    Promise.allSettled([
      fetchFinancialStatements({startDate,endDate,asOfDate:endDate}),
      fetchManagementReport({startDate,endDate}),
    ]).then(([financial,operating]) => {
      if (active) setResults({statements: financial.status === 'fulfilled' ? financial.value : null, management: operating.status === 'fulfilled' ? operating.value : null, loading:false});
    });
    return () => { active = false; };
  }, []);
  const metrics = ownerIndicators({ summary:canViewCash ? summary : null, ...results }).filter(metric => canViewCash || metric.label !== 'Cash and bank');
  return <section className="owner-overview" aria-label="Owner performance overview">
    <div className="dashboard-section-heading"><div><div className="dashboard-eyebrow">This month</div><h2>Business at a glance</h2></div></div>
    <p className="owner-overview-note">Posted records only. Missing or unmatched costs stay blank.</p>
    <div className="owner-indicators">{metrics.map(metric => <Link href={metric.href} className="owner-indicator" key={metric.label}>
      <span>{metric.label}</span><strong>{metric.value}</strong><small>{metric.note}</small><span className="owner-indicator-arrow" aria-hidden="true">↗</span>
    </Link>)}</div>
  </section>;
}

export default function DashboardPage() {
  const { user } = useAppShell();
  const canAny = (...keys) => keys.some((key) => canAccess(user, key));
  const [summary, setSummary] = useState(null);
  const [error, setError] = useState('');
  const financeView = canAccess(user, 'reports.view') || canAccess(user, 'journals.view');
  const ownerView = ['owner','admin'].includes(user?.role) && canAccess(user,'reports.view');
  const [activeTab, setActiveTab] = useState('arrivals');

  useEffect(() => {
    getDashboard().then(setSummary).catch((requestError) => setError(requestError.message || 'Failed to load dashboard.'));
  }, []);

  const tableCards = useMemo(() => {
    const cards = Array.isArray(summary?.dashboard_widget_cards) ? summary.dashboard_widget_cards : [];
    return cards.filter((card) => card.type === 'table').slice(0, 4);
  }, [summary]);

  const commandCenter = summary?.command_center || {};
  const rows = movementRows(commandCenter, activeTab);
  const beds24 = commandCenter.beds24_sync || {};
  const pendingReview = Number(summary?.pending_by_workflow?.integration_review ?? summary?.pending_review ?? 0);
  const openFolioAlerts = commandCenter.open_folio_alerts || [];
  const hotel = summary?.hotel_performance || {};
  const hotelMonth = hotel.current_month || {};
  const previousHotelMonth = hotel.previous_month || {};
  const hotelTrend = hotel.monthly_trend || [];
  const roomUtilization = hotel.room_utilization || [];
  // Determine hotel inventory from available room-night capacity, not an absent API flag.
  const hasHotelInventory = Number(hotelMonth.available_room_nights || 0) > 0;

  const primaryMetrics = financeView ? [
    { label: 'Cash and bank', value: currency(Number(summary?.cash_on_hand || 0) + Number(summary?.bank_balance || 0), 2), note: 'Current cash and bank balances', href: '/cashflow' },
    { label: 'Receivables due', value: currency(summary?.receivables_due, 2), note: `${plain(summary?.receivables_overdue || 0)} overdue receivables`, href: '/cashflow/receivables' },
    { label: 'Bills to pay', value: currency(summary?.payables_due, 2), note: `${plain(summary?.payables_overdue || 0)} overdue bills`, href: '/cashflow/payables' },
    { label: 'Reconciliation needed', value: plain(summary?.unreconciled_accounts || 0), note: 'Accounts requiring reconciliation', href: '/cashflow/reconciliation' },
  ] : [
    {
      label: 'Arrivals today',
      value: plain((commandCenter.arrivals || []).length),
      note: 'Confirmed arrivals requiring front-desk attention',
      href: '/bookings?view=arrivals',
    },
    {
      label: 'Departures today',
      value: plain((commandCenter.departures || []).length),
      note: 'Stays due for settlement and checkout',
      href: '/bookings?view=departures',
    },
    {
      label: 'Occupancy tonight',
      value: `${Number(summary?.occupancy_rate || 0).toLocaleString('en-PH', { maximumFractionDigits: 1 })}%`,
      note: `${plain(summary?.in_house_guests || summary?.bookings_checked_in || 0)} in-house guests`,
      href: '/bookings?view=in-house',
    },
    {
      label: 'Balances needing follow-up',
      value: currency(openFolioAlerts.reduce((total, folio) => total + Number(folio.balance || 0), 0), 2),
      note: `${plain(openFolioAlerts.length)} guest folios surfaced as exceptions`,
      href: '/room-folios',
    },
  ];

  const actionItems = [
    ...(canAny('reports.view') ? [{
      href: '/reconciliation-center',
      title: 'Review reconciliation workstreams',
      note: 'Journal evidence, cash close, integration intake, and period-close checks',
      tone: 'info', label: 'Open',
    }] : []),
    ...(canAny('approvals.view') ? [{ href: '/approvals', title: 'Review pending approvals', note: `${plain(summary?.pending_approvals || 0)} items awaiting approval`, tone: summary?.pending_approvals ? 'warn' : 'ok', label: summary?.pending_approvals ? 'Review' : 'Clear' }] : []),
    ...(canAny('review_inbox.act') ? [{
      href: '/review-inbox',
      title: 'Validate connected-app events',
      note: `${plain(pendingReview)} event${pendingReview === 1 ? '' : 's'} waiting for Accounting review`,
      tone: pendingReview > 0 ? 'warn' : 'ok',
      label: pendingReview > 0 ? 'Review' : 'Clear',
    }] : []),
    ...(canAny('folios.manage') ? [{
      href: '/room-folios',
      title: 'Resolve guest balances',
      note: `${plain(openFolioAlerts.length)} open folio exception${openFolioAlerts.length === 1 ? '' : 's'}`,
      tone: openFolioAlerts.length ? 'warn' : 'ok',
      label: openFolioAlerts.length ? 'Due' : 'Clear',
    }] : []),
    ...(canAny('bookings.view', 'cashflow.view', 'reports.view') ? [{
      href: '/channel-payouts',
      title: 'Reconcile channel settlements',
      note: 'Compare expected payout, commission, received amount, and variance',
      tone: 'info',
      label: 'Open',
    }] : []),
    ...(canAny('cashflow.reconcile') ? [{
      href: '/cashflow/daily-cash',
      title: 'Complete cash close',
      note: 'Count drawers, explain variances, and submit the daily close',
      tone: 'info',
      label: 'Open',
    }] : []),
  ];

  const integrations = [
    {
      name: 'Inventory & Procurement',
      status: 'Not verified',
      tone: 'info',
      text: `${plain(summary?.low_stock_count || 0)} low-stock alert${Number(summary?.low_stock_count || 0) === 1 ? '' : 's'}. Stock quantities are maintained in Inventory & Procurement.`,
      href: '/inventory-items',
      permission: 'inventory.view',
    },
    {
      name: 'Staff & Payroll',
      status: 'Not verified',
      tone: 'info',
      text: `${plain(summary?.people_payroll?.payroll_periods_pending || 0)} payroll period${Number(summary?.people_payroll?.payroll_periods_pending || 0) === 1 ? '' : 's'} pending.`,
      href: '/payroll-periods',
      permission: 'payroll_periods.view',
    },
    {
      name: 'POS Cloud',
      status: 'Not verified',
      tone: 'info',
      text: `${plain((commandCenter.room_charge_review || []).length)} recent room-charge line${(commandCenter.room_charge_review || []).length === 1 ? '' : 's'} available for review.`,
      href: '/restaurant-ops',
      permission: 'restaurant.view',
    },
    {
      name: 'Beds24',
      status: beds24.status ? `Last event: ${beds24.status}` : 'No sync recorded',
      tone: String(beds24.status || '').toLowerCase().includes('fail') ? 'danger' : 'info',
      text: beds24.processed_at ? `Last processed: ${beds24.processed_at}. Check integration logs for current status.` : 'No successful sync time is available. Check integration logs.',
      href: '/integrations/beds24',
      permission: 'integrations.view',
    },
  ].filter((item) => canAny(item.permission));

  return (
    <div className="dashboard-page dashboard-page--operational">
      <section className="dashboard-hero dashboard-hero--compact">
        <div>
          <div className="dashboard-eyebrow">Operations summary</div>
          <h1>{timeGreeting()}, {firstName(user)}</h1>
          <p>{ownerView ? 'Sales, costs, cash and profit.' : financeView ? 'Cash balances, receivables, payables, approvals, and period-close status.' : 'Guest movements, folio balances, and daily cash-close status.'}</p>
          {!!error && <div className="notice danger" style={{ marginTop: 12 }}>{error}</div>}
        </div>
        <div className="dashboard-actions">
          {financeView ? canAny('reports.view') && <Link href="/reports" className="button-link primary-link">Review financial reports</Link> : canAny('bookings.create') && <Link href="/bookings?create=1" className="button-link primary-link">New booking</Link>}
          {financeView ? canAny('cashflow.view') && <Link href="/cashflow/daily-cash" className="button-link secondary-link">Daily cash close</Link> : canAny('bookings.view') && <Link href="/bookings/calendar" className="button-link secondary-link">Open calendar</Link>}
          {canAny('dashboard.view', 'cashflow.view') && <Link href="/start-of-day" className="button-link secondary-link">Start-of-day checks</Link>}
        </div>
      </section>

      {!summary && !error && <div className="dashboard-panel dashboard-loading">Loading today’s accounting overview…</div>}

      {!!summary && (
        <>
          {ownerView && <OwnerOverview key={user?.id || user?.username} summary={summary} canViewCash={canAccess(user,'cashflow.view')} />}
          {ownerView && canAccess(user,'cashflow.view') ? <details className="dashboard-secondary-details owner-cash-details"><summary>Cash, bills and collections</summary><section className="dashboard-metrics" aria-label="Today’s key indicators">
            {primaryMetrics.filter(metric => !ownerView || canAccess(user,'cashflow.view')).map((metric) => (
              <Link href={metric.href} className="dashboard-metric dashboard-metric--link" key={metric.label}>
                <div className="dashboard-metric-label">{metric.label}</div>
                <div className="dashboard-metric-value">{metric.value}</div>
                <div className="dashboard-metric-note">{metric.note}</div>
              </Link>
            ))}
          </section></details> : !ownerView && <section className="dashboard-metrics" aria-label="Today’s key indicators">
            {primaryMetrics.map((metric) => (
              <Link href={metric.href} className="dashboard-metric dashboard-metric--link" key={metric.label}>
                <div className="dashboard-metric-label">{metric.label}</div>
                <div className="dashboard-metric-value">{metric.value}</div>
                <div className="dashboard-metric-note">{metric.note}</div>
              </Link>
            ))}
          </section>}

          <section className="hotel-performance-section">
            <div className="dashboard-section-heading">
              <div><div className="dashboard-eyebrow">Hotel performance</div><h2>{hotel.period_label || 'Current month'}</h2></div>
              {canAny('bookings.view') && <Link href="/bookings/calendar" className="button-link secondary-link">Booking calendar</Link>}
            </div>
            <div className="hotel-kpis">
              <article><span>Occupancy MTD</span><strong>{hasHotelInventory ? percent(hotelMonth.occupancy_rate) : '—'}</strong><small>{hasHotelInventory ? delta(hotelMonth.occupancy_rate, previousHotelMonth.occupancy_rate, 'percent') : 'No active room inventory'}</small></article>
              <article><span>Estimated booking value</span><strong>{hasHotelInventory ? currency(hotelMonth.room_revenue) : '—'}</strong><small>Estimated gross booking value</small></article>
              <article><span>ADR</span><strong>—</strong><small>Requires verified room-only revenue</small></article>
              <article><span>RevPAR</span><strong>—</strong><small>Requires verified room-only revenue</small></article>
              <article><span>Room nights</span><strong>{hasHotelInventory ? plain(hotelMonth.room_nights) : '—'} <em>/ {hasHotelInventory ? plain(hotelMonth.available_room_nights) : '—'}</em></strong><small>Occupied / available</small></article>
            </div>
            <div className="hotel-visual-grid">
              <article className="dashboard-panel hotel-chart-panel">
                <div className="dashboard-panel-head"><div><h2>Occupancy trend</h2><p>Monthly occupied room nights as a share of available room nights.</p></div><span className="chart-current">{hasHotelInventory ? percent(hotelMonth.occupancy_rate) : '—'}</span></div>
                {hasHotelInventory ? <TrendChart rows={hotelTrend} /> : <p className="hotel-empty-state">Configure active rooms to calculate occupancy trends.</p>}
              </article>
              <article className="dashboard-panel hotel-chart-panel">
                <div className="dashboard-panel-head"><div><h2>Estimated booking value</h2><p>Gross booking value allocated across stay nights; may include extras.</p></div></div>
                {hasHotelInventory && hotelTrend.some((row) => Number(row.room_revenue || 0) > 0) ? <RevenueBars rows={hotelTrend} /> : <p className="hotel-empty-state">No booking value available for this period.</p>}
              </article>
            </div>
            {!!roomUtilization.length && <article className="dashboard-panel room-performance-panel">
              <div className="dashboard-panel-head"><div><h2>Room utilization</h2><p>Current-month occupied nights and allocated booking value by room.</p></div></div>
              <div className="room-utilization-list">
                {roomUtilization.slice(0, 10).map((row) => <div className="room-utilization-row" key={row.room}>
                  <strong>{row.room}</strong>
                  <div className="utilization-track"><span style={{ width: `${Math.min(100, Number(row.utilization_rate || 0))}%` }} /></div>
                  <b>{percent(row.utilization_rate)}</b>
                  <span>{plain(row.room_nights)} nights</span>
                  <span>{currency(row.room_revenue)}</span>
                </div>)}
              </div>
            </article>}
          </section>

          <section className={financeView ? "dashboard-main-grid dashboard-main-grid--finance" : "dashboard-main-grid"}>
            <article className="dashboard-panel">
              <div className="dashboard-panel-head">
                <div>
                  <h2>Today’s guest movement</h2>
                  <p>Arrivals, departures, and in-house stays affecting collections and settlement.</p>
                </div>
                {canAny('bookings.view') && <Link href="/bookings/calendar" className="button-link secondary-link">Calendar</Link>}
              </div>
              <div className="movement-tabs" role="group" aria-label="Guest movement">
                {[
                  ['arrivals', 'Arrivals', commandCenter.arrivals || []],
                  ['departures', 'Departures', commandCenter.departures || []],
                  ['in_house', 'In-house', commandCenter.in_house || []],
                ].map(([key, label, items]) => (
                  <button key={key} type="button" aria-pressed={activeTab === key} className={activeTab === key ? 'movement-tab active' : 'movement-tab'} onClick={() => setActiveTab(key)}>
                    {label} <span className="badge">{items.length}</span>
                  </button>
                ))}
              </div>
              <div className="movement-list">
                {rows.slice(0, 8).map((row) => (
                  (canAny('bookings.view') ? <Link href={`/bookings/${row.id}`} className="movement-row" key={`${activeTab}-${row.id}`}>
                    <span><strong>{row.guest_name || 'Guest not set'}</strong><small>{row.booking_ref || row.reference_no || `Booking #${row.id}`}</small></span>
                    <span><strong>{row.room_name || 'Room pending'}</strong><small>{row.check_in || '—'} to {row.check_out || '—'}</small></span>
                    <span><strong>{row.channel || 'Direct'}</strong><small>{String(row.status || activeTab).replaceAll('_', ' ')}</small></span>
                    <span className="movement-amount">{currency(row.folio_balance || 0)}<small>balance</small></span>
                  </Link> : <div className="movement-row" key={`${activeTab}-${row.id}`}>
                    <span><strong>{row.guest_name || 'Guest not set'}</strong><small>{row.booking_ref || row.reference_no || `Booking #${row.id}`}</small></span>
                    <span><strong>{row.room_name || 'Room pending'}</strong><small>{row.check_in || '—'} to {row.check_out || '—'}</small></span>
                    <span><strong>{row.channel || 'Direct'}</strong><small>{String(row.status || activeTab).replaceAll('_', ' ')}</small></span>
                    <span className="movement-amount">{currency(row.folio_balance || 0)}<small>balance</small></span>
                  </div>)
                ))}
                {!rows.length && <div className="empty-state"><strong>No {activeTab.replaceAll('_', '-')} records today</strong><span>There are no records requiring action in this view.</span></div>}
              </div>
            </article>

            <aside className="dashboard-panel dashboard-action-center">
              <div className="dashboard-panel-head"><div><h2>Action center</h2><p>Only items that can block service, settlement, or posting.</p></div></div>
              <div className="action-list">
                {actionItems.map((action) => (
                  <Link href={action.href} className="action-item" key={action.href}>
                    <span><strong>{action.title}</strong><small>{action.note}</small></span>
                    <span className={`badge ${action.tone}`}>{action.label}</span>
                  </Link>
                ))}
              </div>
            </aside>
          </section>

          <section className="dashboard-panel dashboard-integrations-panel">
            <div className="dashboard-panel-head">
              <div><h2>Connected applications</h2><p>Retained records do not prove a live connection. Open an integration to verify its latest activity.</p></div>
              {canAny('review_inbox.view', 'integrations.view', 'approvals.view') && <Link href="/review-inbox" className="button-link secondary-link">Open Review Inbox</Link>}
            </div>
            <div className="dashboard-integrations">
              {integrations.map((item) => (
                <article className="integration-card" key={item.name}>
                  <div className="integration-card-head"><strong>{item.name}</strong><span className={`badge ${item.tone}`}>{item.status}</span></div>
                  <p>{item.text}</p>
                  <Link href={item.href} className="button-link secondary-link">Open</Link>
                </article>
              ))}
            </div>
          </section>

          {!!tableCards.length && (
            <details className="dashboard-secondary-details">
              <summary>Additional management widgets</summary>
              <div className="dashboard-secondary-grid">
                {tableCards.map((card) => <DashboardTable key={card.key} card={card} />)}
              </div>
            </details>
          )}
        </>
      )}
    </div>
  );
}
