import { useEffect, useMemo, useState } from 'react';
import { request } from '../utils/api.js';
import { useI18n } from '../utils/i18n.jsx';
import { usePageFilters } from '../utils/usePageFilters.js';
import { downloadXlsx, downloadMultiSheetXlsx } from '../utils/xlsx.js';
import { Spinner } from '../components/StatusChip.jsx';
import { makeMatcher } from '../components/DataTable.jsx';
import BuyerCardLink from '../components/BuyerCardLink.jsx';
import FulfillmentModelFilter, { FulfillmentModelBadge } from '../components/FulfillmentModelFilter.jsx';
import { ECONOMICS_GROUPS, ALL_ECONOMICS_COLUMNS, COMPACT_ECONOMICS_KEYS, loadEconomicsColumns } from '../utils/economicsColumns.js';
import { roundHalfAwayFromZero, marketplaceName } from '../utils/formats.js';

const CATEGORY_LABELS_RU = {
  delivery: 'Услуги доставки',
  partners: 'Услуги партнёров',
  promotion: 'Продвижение и реклама',
  fbo: 'Услуги FBO',
  other_services: 'Другие услуги и штрафы',
  compensation: 'Компенсации и декомпенсации',
  other_accruals: 'Прочие начисления',
  marketing: 'Маркетинг и реклама',
  acquiring: 'Приём и перевод платежей',
  logistics: 'Логистика',
  reverse_logistics: 'Обратная логистика',
  storage: 'Хранение',
  cross_docking: 'Кросс-докинг',
  commission: 'Комиссия',
};
const button = 'min-h-[40px] rounded-lg border border-[var(--color-outline-variant)] px-3 py-2 text-sm hover:bg-[var(--color-surface-container)] transition-colors';
const ESTIMATED_KEYS = new Set([
  'commission', 'commission_unit', 'commission_pct', 'commission_rf', 'commission_cis',
  'mp_cost', 'mp_cost_unit', 'mp_cost_pct',
  'acquiring', 'acquiring_unit', 'acquiring_pct',
  'logistics', 'logistics_unit', 'logistics_pct',
  'net_accrued', 'net_accrued_unit',
  'operating', 'operating_unit', 'operating_pct',
  'profit', 'profit_unit', 'profit_pct', 'roi',
]);
function format(value,col,estimated=false) {
  if (value==null) return '—';
  if (col.type==='text') return String(value);
  const rounded = col.type==='percent'
    ? roundHalfAwayFromZero(Number(value)*100, 2)
    : roundHalfAwayFromZero(value, 2);
  const formatted = col.type==='percent'
    ? Number(rounded).toLocaleString('ru-RU',{maximumFractionDigits:2})+'%'
    : Number(rounded).toLocaleString('ru-RU',{
        minimumFractionDigits: (col.key==='profit_unit'||col.key==='profit_per_unit')?2:0,
        maximumFractionDigits: 2,
      });
  return estimated && ESTIMATED_KEYS.has(col.key) ? `≈ ${formatted}` : formatted;
}
const BUCKET_TABS = [
  { id: 'all', label: 'Все' },
  { id: 'F', label: 'F (начисления)' },
  { id: 'recalculation', label: 'Пересчёт' },
  { id: 'E', label: 'E (ЕАЭС)' },
  { id: 'A', label: 'A (реклама)' },
  { id: 'C', label: 'C (себестоимость)' },
  { id: 'tax', label: 'Налог' },
  { id: 'external', label: 'Внешние' },
  { id: 'unallocated', label: 'Без привязки' },
];
const colToBucket = (colKey, row) => {
  if (row?.sku === 'unallocated') return 'unallocated';
  if (colKey === 'recalculation_in_f') return 'recalculation';
  if (colKey === 'eaeu_net' || colKey === 'revenue_cis' || colKey === 'buyer_cis') return 'E';
  if (colKey === 'ad_transferred' || colKey === 'marketing' || colKey === 'marketing_unit') return 'A';
  if (colKey === 'cogs' || colKey === 'cogs_unit') return 'C';
  if (colKey === 'tax' || colKey === 'tax_unit' || colKey === 'tax_main') return 'tax';
  if (colKey === 'external' || colKey === 'external_unit') return 'external';
  if (colKey === 'direct_accruals_f' || colKey === 'revenue' || colKey === 'commission') return 'F';
  return 'all';
};
const ECONOMICS_OPERATIONS_EXPORT_COLUMNS = [
  { label: 'Площадка', type: 'text', width: 16 },
  { label: 'Магазин', type: 'text', width: 20 },
  { label: 'Номер заказа', type: 'text', width: 22 },
  { label: 'Артикул продавца', type: 'text', width: 22 },
  { label: 'SKU', type: 'text', width: 18 },
  { label: 'Дата', type: 'date', width: 14 },
  { label: 'Источник', type: 'text', width: 20 },
  { label: 'ID операции', type: 'text', width: 24 },
  { label: 'Тип', type: 'text', width: 28 },
  { label: 'Вклад в Q', type: 'integer', width: 12 },
  { label: 'Сумма со знаком', type: 'money', width: 18 },
  { label: 'Участие в прибыли', type: 'text', width: 16 },
  { label: 'Основание привязки', type: 'text', width: 28 },
  { label: 'Статус заказа', type: 'text', width: 18 },
  { label: 'ID позиции', type: 'text', width: 20 },
  { label: 'Первичный ключ события', type: 'text', width: 32 },
  { label: 'Ссылка на сторно', type: 'text', width: 24 },
  { label: 'Дата исходного заказа', type: 'text', width: 28 },
  { label: 'Режим начислений Ozon', type: 'text', width: 28 },
  { label: 'ID типа начисления Ozon', type: 'text', width: 22 },
  { label: 'Источник названия услуги', type: 'text', width: 28 },
];
const balanceStatusLabel = (v) => ({matched:'Сверено с балансом Ozon',mismatch:'Есть расхождения по дням',partial:'Неполная сверка',unavailable:'Нет данных для сверки',not_applicable:'Выбран XLSX, не API начислений'})[v] || 'Не проверено';
const feeSourceLabel = (v) => ({official_id_dictionary:'Справочник Ozon по ID',official_cpo_report:'Отчёт Ozon CPO по заказам',fee_payload:'Название в ответе API',normalized_accrual:'Нормализованный тип начисления',verified_id_catalog:'Проверенный справочник ID Ozon',id_only:'Только ID'})[v] || '';
const feeRuleLabel = (v) => ({exact_label:'Точное название',legacy_id:'Резервный справочник ID',unclassified:'Не классифицировано'})[v] || v;
const financeRegimeLabel = (v) => ({points:'До 01.12.2026 (баллы)',net_fee:'С 01.12.2026 (фактическая комиссия)',mixed:'Смешанный режим',unknown:'Неизвестна дата заказа'})[v] || '';
const asText = (v) => (v === null || v === undefined ? '' : String(v));
const opOrderId = (op) => asText(op?.order_id ?? op?.order_number ?? op?.posting_number ?? '');
const opAttributionBasis = (op) => asText(op?.binding_basis ?? op?.attribution_basis ?? op?.binding_reason ?? op?.allocation_basis ?? '');
const opIncludedInProfit = (op) => {
  if (typeof op?.participates_in_profit === 'boolean') return op.participates_in_profit ? 'Да' : 'Нет';
  if (typeof op?.included_in_profit === 'boolean') return op.included_in_profit ? 'Да' : 'Нет';
  if (typeof op?.affects_profit === 'boolean') return op.affects_profit ? 'Да' : 'Нет';
  if (typeof op?.excluded_from_profit === 'boolean') return op.excluded_from_profit ? 'Нет' : 'Да';
  if (op?.included_in_profit === 0 || op?.included_in_profit === 'Нет' || op?.included_in_profit === 'no') return 'Нет';
  if (op?.included_in_profit === 1 || op?.included_in_profit === 'Да' || op?.included_in_profit === 'yes') return 'Да';
  if (op?.bucket === 'excluded') return 'Нет';
  return 'Да';
};
const toOperationExportRow = (op) => [
  op?.marketplace ? marketplaceName(op.marketplace) : '',
  asText(op?.account_id ?? op?.shop_name ?? ''),
  opOrderId(op),
  asText(op?.offer_id ?? ''),
  asText(op?.sku ?? ''),
  op?.day ?? op?.event_date ?? '',
  asText(op?.source ?? ''),
  asText(op?.operation_id ?? ''),
  asText(op?.operation_type ?? ''),
  op?.qty_contribution ?? null,
  op?.amount ?? null,
  opIncludedInProfit(op),
  opAttributionBasis(op),
  asText(op?.order_status ?? ''),
  asText(op?.item_id ?? op?.order_item_id ?? ''),
  asText(op?.event_pk ?? op?.event_key ?? ''),
  asText(op?.reversal_ref ?? op?.storno_ref ?? ''),
  asText(op?.order_created_at),
  financeRegimeLabel(op?.finance_regime),
  asText(op?.fee_type_id),
  feeSourceLabel(op?.fee_label_source),
];

export default function Economics() {
  const {t}=useI18n();
  const {query,dateFrom,dateTo,searchParams,marketplace}=usePageFilters();
  const fulfillmentModel = searchParams.get('fulfillmentModel') || '';
  const [data,setData]=useState(null), [error,setError]=useState(''),[loading,setLoading]=useState(true);
  const [keys,setKeys]=useState(()=>loadEconomicsColumns(localStorage));
  const [picker,setPicker]=useState(false),[filtersOpen,setFiltersOpen]=useState(false),[filters,setFilters]=useState({});
  const [search,setSearch]=useState(''),[sort,setSort]=useState({key:'revenue',dir:-1});
  const [calcVersion,setCalcVersion]=useState('v2');
  const [recognitionMode,setRecognitionMode]=useState('operations');
  const [eaeuMode,setEaeuMode]=useState('confirmed');
  const [adMode,setAdMode]=useState('strict');
  const [exporting,setExporting]=useState(false);
  const [exportError,setExportError]=useState('');
  const [drilldown,setDrilldown]=useState(null);
  const [drillOps,setDrillOps]=useState([]);
  const [drillLoading,setDrillLoading]=useState(false);
  useEffect(()=>{try{localStorage.setItem('economics:columns:v1',JSON.stringify(keys));}catch{}},[keys]);
  useEffect(()=>{let active=true;setLoading(true);setError('');
    request('/api/v1/economics',{query:{...query,calc_version:calcVersion,recognition_mode:recognitionMode,eaeu_mode:eaeuMode,ad_mode:adMode,...(fulfillmentModel?{fulfillment_model:fulfillmentModel}:{})}})
      .then(r=>{if(active)setData(r);}).catch(e=>{if(active)setError(String(e.message||e));})
      .finally(()=>{if(active)setLoading(false);});return()=>{active=false;};},[searchParams,calcVersion,recognitionMode,eaeuMode,adMode,fulfillmentModel]);
  const visibleCols=ALL_ECONOMICS_COLUMNS.filter(c=>keys.includes(c.key));
  const groups=ECONOMICS_GROUPS.map(g=>({...g,visible:g.columns.filter(c=>keys.includes(c.key))})).filter(g=>g.visible.length);
  const filtered=useMemo(()=>{
    const matches=ALL_ECONOMICS_COLUMNS.map(c=>[c,makeMatcher(c,filters[c.key]||'')]).filter(([,m])=>m);
    const out=(data?.items||[]).filter(r=>(!search||`${r.offer_id} ${r.title} ${r.sku}`.toLowerCase().includes(search.toLowerCase()))&&matches.every(([c,m])=>m(r[c.key])));
    return [...out].sort((a,b)=>{const x=a[sort.key],y=b[sort.key];if(x==null||y==null)return x==null?(y==null?0:1):-1;
      return (typeof x==='number'?x-y:String(x).localeCompare(String(y),'ru',{numeric:true}))*sort.dir;});
  },[data,search,sort,filters]);
  const toggle=(key)=>{if(key==='offer_id')return;setKeys(old=>old.includes(key)?old.filter(k=>k!==key):[...old,key]);};
  const toggleGroup=(g)=>setKeys(old=>{
    const expanded=g.columns.slice(1).some(c=>old.includes(c.key));
    const remove=new Set(g.columns.map(c=>c.key));
    return [...old.filter(k=>!remove.has(k)),...(expanded?[g.columns[0].key]:g.columns.map(c=>c.key))];});
  const shownValue=(row,col)=>row.sku==='unallocated'&&col.key.endsWith('_unit')?row[col.key.slice(0,-5)]
    :row.sku==='unallocated'&&col.key==='period'?'Суммы за период':row[col.key];
  const skuProfitKeys = new Set(['operating','operating_unit','operating_pct','profit','profit_unit','profit_pct','roi']);
  const missingCellTitle = (row, colKey) => {
    if (row.sku_profit_status === 'preliminary' && skuProfitKeys.has(colKey)) return row.sku_profit_reason;
    if (row[colKey] != null) return undefined;
    if (colKey === 'roi' || colKey === 'profit_pct') {
      if (row.cogs == null) return 'Не задана себестоимость';
      if (row.cogs <= 0) return 'Себестоимость равна 0';
      return row.data_status_reason || 'Прибыль не определена';
    }
    if (colKey === 'bonus_accrued_rub') {
      return row.marketplace === 'ym'
        ? 'Данные отчёта united-netting о начислении баллов не загружены'
        : 'Неприменимо для данной площадки';
    }
    if (colKey === 'bonus_netted_rub') {
      return row.marketplace === 'ym'
        ? 'Данные о зачёте баллов за услуги ЯМ не загружены'
        : 'Неприменимо для данной площадки';
    }
    return row.data_status_reason || undefined;
  };
  const taxDisabled = !data?.tax_enabled || data?.tax_status === 'disabled';
  const enrichRow = (r) => {
    if (!r) return r;
    const rowMp = r.marketplace || marketplace;
    const rowAdStatus = r.ad_allocation_status || data?.ad_allocation_status;
    return {
      ...r,
      sku_profit_status_label: r.sku_profit_status === 'preliminary' ? 'Предварительно: реклама не разнесена' : r.sku_profit_status === 'allocated' ? 'Реклама разнесена' : '—',
      finance_regime_label: financeRegimeLabel(r.ozon_finance_regime),
      completeness_reasons_text: Array.isArray(r.completeness_reasons) && r.completeness_reasons.length ? r.completeness_reasons.join('; ') : (r.data_status_reason || ''),
      eaeu_mode_label: (rowMp === 'wb' || rowMp === 'ym')
        ? 'Не применимо'
        : eaeuMode === 'exclude'
          ? 'Без ЕАЭС'
          : eaeuMode === 'preliminary'
            ? 'Предварительно'
            : 'С ЕАЭС (подтв.)',
      ad_mode_label: adMode === 'disabled' || rowAdStatus === 'disabled'
        ? 'Без рекламы'
        : rowAdStatus === 'partial'
          ? 'Частично'
          : rowAdStatus === 'unallocated'
            ? 'До распределения'
            : 'Подтверждено',
      tax_mode_label: data?.tax_mode || (taxDisabled ? 'До налога' : 'С налогом'),
      updated_at_label: data?.updated_at || data?.last_finance_report_at || '',
    };
  };
  const openDrilldown = (row, bucket = 'all') => {
    if (!row || row.sku === 'total') return;
    setDrilldown({ row, bucket });
    setDrillLoading(true);
    setDrillOps([]);
    request('/api/v1/economics/operations', {
      query: {
        ...query,
        marketplace: row.marketplace || query.marketplace,
        account_id: row.account_id || query.account_id,
        sku: row.sku,
        bucket,
        recognition_mode: recognitionMode,
        eaeu_mode: eaeuMode,
        ad_mode: adMode,
        ...(fulfillmentModel ? { fulfillment_model: fulfillmentModel } : {}),
      },
    })
      .then((res) => setDrillOps(res?.operations || []))
      .catch(() => setDrillOps([]))
      .finally(() => setDrillLoading(false));
  };
  const hasActiveSkuFilter = Boolean(search.trim()) || Object.values(filters).some(Boolean);
  const filteredTotal = useMemo(() => {
    const skuFiltered = filtered.filter((r) => r.sku !== 'unallocated');
    if (!hasActiveSkuFilter || !skuFiltered.length) return null;
    const sumField = (k) => skuFiltered.some((r) => r[k] == null) ? null : skuFiltered.reduce((acc, r) => acc + Number(r[k] || 0), 0);
    const q = skuFiltered.reduce((acc, r) => acc + Number(r.qty || 0), 0);
    const rev = skuFiltered.reduce((a, r) => a + Number(r.revenue || 0), 0);
    const marginBase = skuFiltered.reduce((a,r)=>a+Number(r.margin_revenue_base ?? r.revenue ?? 0),0);
    const cogs = sumField('cogs');
    const isInc = skuFiltered.some((r) => r.completeness_status === 'incomplete');
    const p = isInc ? null : sumField('profit');
    const op = isInc ? null : sumField('operating');
    const prelim = skuFiltered.reduce((acc, r) => acc + Number(r.preliminary_profit ?? r.profit ?? 0), 0);
    return enrichRow({
      sku: 'filtered_total',
      offer_id: `Итого по выбранным SKU (${skuFiltered.length})`,
      period: 'Выборка',
      abc: '—',
      qty: q,
      sales_qty: skuFiltered.reduce((a, r) => a + Number(r.sales_qty || 0), 0),
      returns_qty: skuFiltered.reduce((a, r) => a + Number(r.returns_qty || 0), 0),
      sales_cis: skuFiltered.reduce((a, r) => a + Number(r.sales_cis || 0), 0),
      revenue: rev,
      buyer_revenue: sumField('buyer_revenue'),
      commission: skuFiltered.reduce((a, r) => a + Number(r.commission || 0), 0),
      mp_cost: skuFiltered.reduce((a, r) => a + Number(r.mp_cost || 0), 0),
      marketing: skuFiltered.reduce((a, r) => a + Number(r.marketing || 0), 0),
      operating: op,
      tax: skuFiltered.reduce((a, r) => a + Number(r.tax || 0), 0),
      external: skuFiltered.reduce((a, r) => a + Number(r.external || 0), 0),
      cogs,
      profit: p,
      profit_unit: p != null && q > 0 ? roundHalfAwayFromZero(p / q, 2) : null,
      margin_revenue_base: marginBase,
      margin_revenue_basis: 'Сумма баз выбранных SKU',
      eaeu_cogs: sumField('eaeu_cogs'),
      profit_pct: p != null && marginBase > 0 ? p / marginBase : null,
      roi: p != null && cogs != null && cogs > 0 ? p / cogs : null,
      preliminary_profit: prelim,
      direct_accruals_f: skuFiltered.reduce((a, r) => a + Number(r.direct_accruals_f || 0), 0),
      recalculation_in_f: skuFiltered.reduce((a, r) => a + Number(r.recalculation_in_f || 0), 0),
      eaeu_net: skuFiltered.reduce((a, r) => a + Number(r.eaeu_net || 0), 0),
      ad_transferred: skuFiltered.reduce((a, r) => a + Number(r.ad_transferred || 0), 0),
      divisor_q: q,
      completeness_status: isInc ? 'incomplete' : 'complete',
      sku_profit_status: skuFiltered.some(r=>r.sku_profit_status==='preliminary') ? 'preliminary' : 'allocated',
      sku_profit_reason: skuFiltered.some(r=>r.sku_profit_status==='preliminary') ? 'Прибыль выборки предварительная: реклама распределена не полностью' : null,
    });
  }, [hasActiveSkuFilter, filtered, eaeuMode, adMode, data]);
  const exportView=async (fullContract = false)=>{
    if (exporting) return;
    setExportError('');
    const cols=fullContract ? ALL_ECONOMICS_COLUMNS : visibleCols;
    const showDataStatus = !fullContract && Boolean(
      (data.finance_status && data.finance_status !== 'complete')
      || data.data_status_reason
      || filtered.some((r) => Boolean(r.data_status_reason || r.is_estimated || r.sku_profit_status==='preliminary'))
    );
    const rowsToExport = [data.total, ...filtered].filter(Boolean).map(enrichRow).map((r) => {
      const base = cols.map((c) => {
        const val = shownValue(r, c);
        return val === undefined ? null : val;
      });
      if (showDataStatus) {
        const rowEstimated = Boolean(r.is_estimated || (r.sku === 'total' && data.is_estimated));
        const rowReason = [r.data_status_reason || (r.sku === 'total' ? data.data_status_reason : null), r.sku_profit_reason].filter(Boolean).join('; ');
        base.push(
          r.sku === 'unallocated'
            ? '—'
            : rowReason || (rowEstimated ? 'Расчётная оценка' : 'Подтверждено')
        );
      }
      return base;
    });
    const colCount = cols.length + (showDataStatus ? 1 : 0);
    if (!fullContract) {
      const taxRow = new Array(colCount).fill('');
      taxRow[0] = 'Налогообложение';
      if (taxRow.length > 1) {
        taxRow[1] = taxDisabled
          ? 'Без учёта налога'
          : `${data.tax_label || `Налог ${data.tax_rate_pct}%`} · ${
              data.tax_status === 'error'
                ? `ошибка расчёта (${data.tax_error_reason || 'прибыль предварительная'})`
                : data.tax_estimate
                  ? 'предварительная оценка'
                  : 'по закрытым отчётам реализации'
            }`;
      }
      rowsToExport.unshift(taxRow);
    }
    if (showDataStatus) {
      const modeRow = new Array(colCount).fill('');
      modeRow[0] = 'Режим расчёта';
      if (modeRow.length > 1) {
        modeRow[1] = data.data_status_reason || data.finance_error_message || 'Частичные или оценочные данные';
      }
      if (
        modeRow.length > 2
        && data.finance_error_message
        && data.finance_error_message !== modeRow[1]
      ) {
        modeRow[2] = data.finance_error_message;
      }
      rowsToExport.unshift(modeRow);
    }
    if (Math.abs(data.unreconciled_delta || 0) > 0.01) {
      const deltaRow = new Array(colCount).fill('');
      deltaRow[0] = 'Неразобранная разница сверки';
      if (deltaRow.length > 1) deltaRow[1] = Number((data.unreconciled_delta || 0).toFixed(2));
      rowsToExport.push(deltaRow);
    }
    if (data.reconciliation_status === 'unavailable') {
      const statusRow = new Array(colCount).fill('');
      statusRow[0] = 'Статус сверки';
      if (statusRow.length > 1) statusRow[1] = data.reconciliation_message || 'Сверка недоступна — нет финансовых данных';
      rowsToExport.push(statusRow);
    }
    for (const [aid, control] of Object.entries(data.ozon_balance_reconciliation || {})) {
      const statusRow = new Array(colCount).fill('');
      statusRow[0] = `Баланс Ozon · ${aid}`;
      if (colCount > 1) statusRow[1] = `${balanceStatusLabel(control.status)} (${control.compared_days}/${control.requested_days} дн.)`;
      rowsToExport.push(statusRow);
    }
    const exportHeaders = cols.map(c=>({label:c.groupLabel?`${c.groupLabel} · ${c.label}`:c.label,type:c.type==='image'?'text':c.type,width:c.type==='text'?24:18}));
    if (showDataStatus) {
      exportHeaders.push({label:'Статус данных',type:'text',width:34});
    }
    const fileName = `Экономика ${dateFrom}–${dateTo}`;
    if (!fullContract) {
      downloadXlsx(fileName, 'Экономика', exportHeaders, rowsToExport);
      return;
    }
    setExporting(true);
    try {
      const opsRes = await request('/api/v1/economics/operations', {
        query: {
          ...query,
          bucket: 'all',
          recognition_mode: recognitionMode,
          eaeu_mode: eaeuMode,
          ad_mode: adMode,
          ...(fulfillmentModel ? { fulfillment_model: fulfillmentModel } : {}),
        },
      });
      const allOps = Array.isArray(opsRes?.operations) ? opsRes.operations : [];
      const allowedKeys = new Set(
        filtered.map((r) => `${r.marketplace || ''}:${r.account_id || ''}:${r.sku}`)
      );
      const allowedSkus = new Set(filtered.map((r) => String(r.sku)));
      const matchingOps = !hasActiveSkuFilter
        ? allOps
        : allOps.filter((op) => {
            const opSku = String(op?.sku ?? '');
            const opKey = `${op?.marketplace || ''}:${op?.account_id || ''}:${opSku}`;
            if (allowedKeys.has(opKey)) return true;
            return allowedSkus.has(opSku) && (!op?.marketplace || !op?.account_id);
          });
      const diagnosticsSheets = [];
      const balanceControls = Object.entries(data.ozon_balance_reconciliation || {});
      if (balanceControls.length) diagnosticsSheets.push({
        name:'Сверка Ozon API',
        columns:[{label:'Магазин',type:'text'},{label:'Дата начисления',type:'date'},{label:'Начисления API, ₽',type:'money'},{label:'Баланс total.accrued, ₽',type:'money'},{label:'Разница, ₽',type:'money'},{label:'Статус периода',type:'text'},{label:'Основание',type:'text'}],
        rows:balanceControls.flatMap(([aid,c])=>(c.daily||[]).map(d=>[aid,d.day,d.accrual_rub,d.balance_rub,d.delta_rub,balanceStatusLabel(c.status),c.basis])),
      });
      const cpcRounding = Object.entries(data.ad_reconciliation || {}).flatMap(([aid,c])=>(c.rounding_adjustments||[]).map(d=>[aid,d.campaign_id,d.day,d.sku,d.report_rub,d.adjustment_rub,d.allocated_rub]));
      if (cpcRounding.length) diagnosticsSheets.push({name:'Округление CPC',columns:[{label:'Магазин',type:'text'},{label:'Кампания',type:'text'},{label:'Дата',type:'date'},{label:'SKU',type:'text'},{label:'Отчёт, ₽',type:'money'},{label:'Корректировка, ₽',type:'money'},{label:'Разнесено, ₽',type:'money'}],rows:cpcRounding});
      const cpoControls = Object.entries(data.ozon_cpo_reconciliation || {});
      if (cpoControls.length) diagnosticsSheets.push({
        name:'Сверка CPO Ozon',
        columns:[{label:'Магазин',type:'text'},{label:'Дата начисления',type:'date'},{label:'Начисление 54, ₽',type:'money'},{label:'Отчёты CPO, ₽',type:'money'},{label:'Статус',type:'text'}],
        rows:cpoControls.flatMap(([aid,c])=>(c.daily||[]).map(d=>[aid,d.day,d.finance_rub,d.report_rub,({matched:'Совпало',zero:'Нет расхода',missing:'Отчёт не загружен',mismatch:'Расхождение'})[d.status]||d.status])),
      });
      const feeControls = Object.entries(data.ozon_fee_classification || {});
      if (feeControls.length) diagnosticsSheets.push({
        name:'Виды начислений Ozon',
        columns:[{label:'Магазин',type:'text'},{label:'ID типа Ozon',type:'text'},{label:'Название услуги',type:'text'},{label:'Статья BormoStats',type:'text'},{label:'Основание классификации',type:'text'},{label:'Источник названия',type:'text'},{label:'Количество',type:'integer'},{label:'Сумма со знаком',type:'money'}],
        rows:feeControls.flatMap(([aid,fees])=>fees.map(f=>[aid,f.type_id,f.name,f.category,feeRuleLabel(f.rule),feeSourceLabel(f.label_source),f.count,f.signed_rub])),
      });
      downloadMultiSheetXlsx(fileName, [
        { name: 'Экономика', columns: exportHeaders, rows: rowsToExport },
        {
          name: 'Операции',
          columns: ECONOMICS_OPERATIONS_EXPORT_COLUMNS,
          rows: matchingOps.map(toOperationExportRow),
        },
        ...diagnosticsSheets,
      ]);
    } catch (e) {
      setExportError(`Не удалось сформировать полный Excel с операциями: ${String(e.message || e)}`);
    } finally {
      setExporting(false);
    }
  };
  const multiAccountMarketplaces = useMemo(() => {
    const byMp = {};
    for (const r of data?.items || []) {
      if (!r.marketplace || !r.account_id) continue;
      if (!byMp[r.marketplace]) byMp[r.marketplace] = new Set();
      byMp[r.marketplace].add(r.account_id);
    }
    return new Set(Object.keys(byMp).filter((mp) => byMp[mp].size > 1));
  }, [data]);
  const sticky=(c)=>c.key==='image_url'?{position:'sticky',left:0,zIndex:2,minWidth:56,width:56}:c.key==='offer_id'?{position:'sticky',left:keys.includes('image_url')?56:0,zIndex:2,minWidth:200,maxWidth:200}:{};
  const cell=(row,col)=>{
    if(col.type==='image')return typeof row.image_url === 'string' && /^https?:\/\//i.test(row.image_url)?<img src={row.image_url} alt="" className="h-12 w-10 object-contain mx-auto" loading="lazy" referrerPolicy="no-referrer"/>:null;
    if(row.sku==='unallocated'&&col.key.endsWith('_unit'))return format(row[col.key.slice(0,-5)],{...col,key:col.key.slice(0,-5)});
    if(row.sku==='unallocated'&&col.key==='period')return 'Суммы за период';
    if(col.key==='offer_id'&&row.sku!=='unallocated'&&row.sku!=='total'){
      const rowMp=row.marketplace||marketplace||'ozon';
      const badgeText=row.marketplace?(row.marketplace==='wb'?'WB':row.marketplace==='ym'?'YM':'Ozon'):'';
      const showAcctBadge = row.account_id && multiAccountMarketplaces.has(rowMp);
      return <span className="inline-flex items-center gap-1.5">
        {!marketplace&&badgeText&&<span className="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-[var(--color-surface-container-high)] text-[var(--color-on-surface-variant)] uppercase tracking-wider">{badgeText}</span>}
        {showAcctBadge&&<span className="px-1.5 py-0.5 rounded text-[10px] font-medium bg-[var(--color-surface-container-low)] border border-[var(--color-outline-variant)] text-[var(--color-on-surface-variant)] tabular-nums">{row.account_id}</span>}
        {(fulfillmentModel||row.fulfillment_model==='MIXED'||(Array.isArray(row.fulfillment_models)&&row.fulfillment_models.length>0))&&<FulfillmentModelBadge model={row.fulfillment_model} models={row.fulfillment_models}/>}
        <BuyerCardLink marketplace={rowMp} productId={row.sku}>{row.offer_id||row.sku}</BuyerCardLink>
      </span>;
    }
    return format(row[col.key],col,Boolean(row.is_estimated || (row.sku==='total' && data?.is_estimated) || (row.sku_profit_status==='preliminary' && skuProfitKeys.has(col.key))));
  };
  const hasOzon = marketplace === 'ozon' || (!marketplace && (data?.marketplaces?.includes('ozon') || data?.items?.some(r => r.marketplace === 'ozon')));
  const hasWb = marketplace === 'wb' || (!marketplace && (data?.marketplaces?.includes('wb') || Boolean(data?.source_coverage?.wb)));
  const hasYm = marketplace === 'ym' || (!marketplace && (data?.marketplaces?.includes('ym') || Boolean(data?.ym_sources || data?.source_coverage?.ym)));
  const sourceStatusLabel = (s, mp) => s === 'loaded' || s === 'complete' ? 'загружено' : s === 'rate_limited' ? `лимит API (${mp === 'ym' ? 'HTTP 420' : 'HTTP 429'})` : s === 'partial' ? 'частично' : 'нет данных';
  const ymSources = data?.source_coverage?.ym || data?.ym_sources;
  const wbSources = data?.source_coverage?.wb;
  const ozonSources = data?.source_coverage?.ozon;
  if(loading)return <Spinner/>;
  if(error)return <p role="alert" className="p-4 text-red-700">{error.includes('403') ? 'Для просмотра юнит-экономики по артикулам и себестоимости требуется роль менеджера или администратора.' : `Не удалось загрузить экономику: ${error}`}</p>;
  return <div className="space-y-3 min-w-0">
    <div className="flex flex-wrap gap-2 items-center">
      <button data-tour="compact" className={button} onClick={()=>setKeys(COMPACT_ECONOMICS_KEYS)}>Кратко · {COMPACT_ECONOMICS_KEYS.length} столбцов</button>
      <button data-tour="full" className={button} onClick={()=>setKeys(ALL_ECONOMICS_COLUMNS.map(c=>c.key))}>Полностью · {ALL_ECONOMICS_COLUMNS.length} столбцов</button>
      <button data-tour="columns" className={button} onClick={()=>setPicker(!picker)} aria-expanded={picker}>Столбцы · {visibleCols.length}/{ALL_ECONOMICS_COLUMNS.length}</button>
      <button data-tour="filters" className={button} onClick={()=>setFiltersOpen(!filtersOpen)} aria-pressed={filtersOpen}>Фильтры</button>
      <button data-tour="download" className={button} onClick={()=>exportView(false)} disabled={!data?.items?.length || exporting}>Скачать текущий вид в Excel</button>
      <button data-tour="full-export" className={button} onClick={()=>exportView(true)} disabled={!data?.items?.length || exporting}>{exporting ? 'Формирование Excel…' : 'Скачать полный Excel (CA/CB + расшифровка)'}</button>
      <select aria-label="Версия расчёта" className="min-h-[40px] rounded-lg border px-2 py-1 text-sm" value={calcVersion} onChange={e=>setCalcVersion(e.target.value)}>
        <option value="v2">Расчёт: Новая версия (v2)</option>
        <option value="legacy">Расчёт: Прежняя версия (legacy)</option>
      </select>
      <select data-tour="recognition" aria-label="Режим признания" title="По операциям — по дате события; По доставке — полный жизненный цикл заказа" className="min-h-[40px] rounded-lg border px-2 py-1 text-sm" value={recognitionMode} onChange={e=>setRecognitionMode(e.target.value)}>
        <option value="operations">Признание: По операциям</option>
        <option value="delivery">Признание: По доставке</option>
      </select>
      {(!marketplace || marketplace === 'ozon')&&<select aria-label="Режим ЕАЭС" className="min-h-[40px] rounded-lg border px-2 py-1 text-sm" value={eaeuMode} onChange={e=>setEaeuMode(e.target.value)}>
        <option value="confirmed">ЕАЭС: Подтверждённые</option>
        <option value="exclude">ЕАЭС: Без ЕАЭС</option>
        <option value="preliminary">ЕАЭС: Предварительно</option>
      </select>}
      <select aria-label="Режим рекламы" className="min-h-[40px] rounded-lg border px-2 py-1 text-sm" value={adMode} onChange={e=>setAdMode(e.target.value)}>
        <option value="strict">Реклама: Подтверждённая привязка</option>
        <option value="disabled">Реклама: До распределения</option>
      </select>
      <input data-tour="search" aria-label="Поиск по артикулу" className="min-h-[40px] rounded-lg border px-3 py-2 text-sm" placeholder="Артикул или название" value={search} onChange={e=>setSearch(e.target.value)}/>
    </div>
    <FulfillmentModelFilter />
    {fulfillmentModel && (
      <div className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] px-3 py-2 text-xs text-[var(--color-on-surface-variant)]">
        {t("fulfillment.excludedEconomicsNotice")}
        {Math.abs(data?.excluded_unattributed_rub || 0) > 0.01 ? (
          <>: <span className="font-mono font-semibold">{Number(data.excluded_unattributed_rub).toLocaleString("ru-RU", { maximumFractionDigits: 2 })} ₽</span></>
        ) : null}
      </div>
    )}
    {picker&&<div className="md3-card-elevated p-4 max-h-[45vh] overflow-auto grid grid-cols-1 md:grid-cols-3 xl:grid-cols-4 gap-4" aria-label="Выбор столбцов">
      {ECONOMICS_GROUPS.map(g=><fieldset key={g.id}><legend className="font-semibold text-sm mb-2">{g.label||g.columns[0].label}</legend>
        {g.columns.map(c=><label key={c.key} className="flex gap-2 items-start text-xs py-1"><input type="checkbox" checked={keys.includes(c.key)} disabled={c.key==='offer_id'} onChange={()=>toggle(c.key)}/>{c.label}</label>)}
      </fieldset>)}
    </div>}
    <div className="text-xs text-[var(--color-on-surface-variant)] flex flex-wrap gap-x-4 gap-y-1">
      <span>Артикулов: {filtered.length} · Период: {dateFrom}–{dateTo}</span>
      <span>
        {taxDisabled
          ? 'До налога (без учёта налога)'
          : `${data.tax_label || `Налог ${data.tax_rate_pct}%`} · ${
              data.tax_status === 'error'
                ? 'ошибка расчёта (прибыль предварительная)'
                : data.tax_estimate
                  ? 'оценка по дням / открытым месяцам'
                  : 'по закрытым отчётам реализации'
            }`}
        {' · '}
        <a href="#/taxes" className="underline hover:text-[var(--color-primary)]">Настроить налоги</a>
      </span>
      <span>{hasOzon?`ЕАЭС: ${eaeuMode==='exclude'?'без ЕАЭС':eaeuMode==='preliminary'?'предварительно':'подтверждённые'} · `:''}Полнота: {data.completeness_status==='incomplete'?'Неполные данные':'Полные данные'}{data.updated_at?` · Обновлено: ${data.updated_at}`:''}</span>
      <span>Реклама: {data.ad_allocation_status==='disabled'||data.ad_allocation_status==='unallocated'?'До распределения рекламы':data.ad_allocation_status==='partial'?`Реклама распределена частично (расхождение ${Number(data.ad_discrepancy||0).toLocaleString('ru-RU',{maximumFractionDigits:2})} ₽)`:'Полная привязка'} · по SKU: {(data.ads_sku_linked||0).toLocaleString('ru-RU',{maximumFractionDigits:2})} ₽ · без привязки: {Math.abs(Number(data.ad_unallocated||0)).toLocaleString('ru-RU',{maximumFractionDigits:2})} ₽</span>
      {hasOzon&&<span>СНГ: {data.cis_coverage_complete?`${data.total?.sales_cis??0} шт. · отчёты за весь период`:'период загружен не полностью'}</span>}
      {hasYm&&ymSources&&<span>Источники ЯМ: Заказы ({sourceStatusLabel(ymSources.orders,'ym')}) · Финансы ({sourceStatusLabel(ymSources.finance,'ym')}) · Реклама ({sourceStatusLabel(ymSources.ads,'ym')}) · Себестоимость ({sourceStatusLabel(ymSources.costs,'ym')})</span>}
      {hasWb&&wbSources&&<span>Источники WB: Продажи ({sourceStatusLabel(wbSources.orders,'wb')}) · Отчёт реализации ({sourceStatusLabel(wbSources.finance,'wb')}) · Реклама ({sourceStatusLabel(wbSources.ads,'wb')}) · Себестоимость ({sourceStatusLabel(wbSources.costs,'wb')})</span>}
      {hasOzon&&ozonSources&&<span>Источники Ozon: Продажи ({sourceStatusLabel(ozonSources.orders,'ozon')}) · Финансы ({sourceStatusLabel(ozonSources.finance,'ozon')}) · Реклама ({sourceStatusLabel(ozonSources.ads,'ozon')}) · Себестоимость ({sourceStatusLabel(ozonSources.costs,'ozon')})</span>}
    </div>
    {exportError&&<p role="alert" className="rounded-lg bg-red-50 border border-red-300 p-3 text-sm text-red-800">{exportError}</p>}
    {data.errors?.length>0&&<p role="alert" className="rounded-lg bg-red-50 border border-red-300 p-3 text-sm text-red-800">Ошибка загрузки витрины: {data.errors.join(' ')}</p>}
    {(data.tax_status==='error'||data.tax_error_reason)&&<div role="alert" className="rounded-lg bg-amber-50 border border-amber-300 p-3 text-sm text-amber-950 flex flex-wrap items-center gap-2"><span className="px-2 py-0.5 rounded-full text-xs font-semibold bg-amber-200 text-amber-950">Прибыль предварительная</span><span>{data.tax_error_reason||'Ошибка расчёта налога. Прибыль показана предварительно без учёта налога.'}</span><a href="#/taxes" className="underline font-medium">Проверить настройки налогов</a></div>}
    {data.finance_status&&data.finance_status!=='complete'&&<div role="status" className="rounded-lg bg-amber-50 border border-amber-300 p-3 text-sm text-amber-950 flex flex-wrap items-center gap-2"><span className="px-2 py-0.5 rounded-full text-xs font-semibold bg-amber-200 text-amber-950">Расчётная оценка</span><span>{data.finance_error_message||'Финансовый отчёт за период загружен не полностью. Суммы с «≈» рассчитаны по заказам и тарифам и не являются подтверждённым фактом.'}{data.last_finance_report_at?` Последний успешный отчёт: ${data.last_finance_report_at}.`:''}</span></div>}
    {Math.abs(data.unreconciled_delta||0)>0.01&&<p className="rounded-lg bg-amber-50 border border-amber-200 p-3 text-sm">Неразобранная разница сверки: {(data.unreconciled_delta||0).toLocaleString('ru-RU',{maximumFractionDigits:2})} ₽.</p>}
    {Object.entries(data.ozon_cpo_reconciliation||{}).filter(([,c])=>Math.abs(Number(c.finance_rub||0)-Number(c.linked_rub||0))>=0.005).map(([aid,c])=><p key={`cpo-${aid}`} role="status" className="rounded-lg border p-3 text-sm bg-amber-50 border-amber-200"><strong>Оплата за заказ Ozon ({aid}):</strong> разнесено {Number(c.linked_rub||0).toLocaleString('ru-RU',{maximumFractionDigits:2})} из {Number(c.finance_rub||0).toLocaleString('ru-RU',{maximumFractionDigits:2})} ₽. Подтверждено {(c.matched_days||[]).length} дней с расходом, {(c.zero_days||[]).length} пустых дней. {(c.missing_days||[]).length+(c.mismatch_days||[]).length>0?'Другие дни оставлены в общих расходах.':''}</p>)}
    {Object.entries(data.ozon_balance_reconciliation||{}).map(([aid,c])=>{
      const reconciled=(c.status==='matched'||c.status==='mismatch')&&c.requested_days>0&&c.compared_days===c.requested_days&&!c.source_errors&&c.signed_delta_rub!=null&&Math.abs(Number(c.signed_delta_rub))<0.005;
      const money=value=>format(value,{type:'money'});
      return <details key={`ozon-balance-${aid}`} className={`w-fit max-w-full rounded-lg border px-3 py-2 text-xs ${reconciled?'bg-green-50 border-green-200 text-green-900':'bg-amber-50 border-amber-200 text-amber-950'}`}>
        <summary className="cursor-pointer font-semibold">{reconciled?'Баланс сверён':`Баланс Ozon: ${balanceStatusLabel(c.status)}`} ({aid}) · {c.compared_days}/{c.requested_days} дн.</summary>
        <div className="mt-2 space-y-2">
          <p>Начисления: {money(c.accrual_compared_rub)} ₽ · Баланс: {money(c.balance_compared_rub)} ₽ · Итоговое сальдо: {money(c.signed_delta_rub)} ₽.</p>
          <p>Сумма абсолютных расхождений по датам: {money(c.absolute_delta_rub)} ₽. {balanceStatusLabel(c.status)}.</p>
          {(c.differing_days||[]).length>0&&<div className="overflow-x-auto">
            <table className="text-xs tabular-nums"><thead><tr>{['Дата','Начисления, ₽','Баланс, ₽','Разница, ₽'].map(label=><th key={label} className="px-2 py-1 text-right">{label}</th>)}</tr></thead>
              <tbody>{c.differing_days.map(d=><tr key={d.day} className="border-t border-slate-200"><td className="px-2 py-1">{d.day}</td><td className="px-2 py-1 text-right">{money(d.accrual_rub)}</td><td className="px-2 py-1 text-right">{money(d.balance_rub)}</td><td className="px-2 py-1 text-right">{money(d.delta_rub)}</td></tr>)}</tbody>
            </table>
          </div>}
          {(c.missing_accrual_days||[]).length>0&&<p>Нет начислений за даты: {c.missing_accrual_days.join(', ')}.</p>}
          {(c.missing_balance_days||[]).length>0&&<p>Нет баланса за даты: {c.missing_balance_days.join(', ')}.</p>}
          <p>Сверка начислений магазина по датам, без отдельного отчёта ЕАЭС; суммы не корректируются автоматически.</p>
        </div>
      </details>;
    })}
    {Object.values(data.ozon_fee_classification||{}).flat().some(f=>f.rule==='unclassified')&&<p role="status" className="rounded-lg border bg-amber-50 border-amber-200 p-3 text-sm">Некоторые типы услуг Ozon не классифицированы. Суммы сохранены в прочих услугах; ID и названия доступны в полном Excel.</p>}
    {data.reconciliation_status==='unavailable'&&<p className="rounded-lg bg-amber-50 border border-amber-200 p-3 text-sm">{data.reconciliation_message||'Сверка недоступна — нет финансовых данных'}.</p>}
    {data.missing_costs?.length>0&&<p className="rounded-lg bg-amber-50 border border-amber-200 p-3 text-sm">Не задана себестоимость: {data.missing_costs.join(', ')}. Прибыль этих артикулов и общий итог прибыли не определены.</p>}
    {data.external_period_incomplete&&<p className="rounded-lg bg-amber-50 border border-amber-200 p-3 text-sm">Есть внешние расходы за целый месяц. Их сумма за выбранные дни не определена; прибыль без этих данных не рассчитывается.</p>}
    {Object.values(filters).some(Boolean)&&<button className={button} onClick={()=>setFilters({})}>Сбросить фильтры</button>}
    <div className="table-scroll rounded-xl border border-[var(--color-outline-variant)] max-w-full" style={{maxHeight:'68vh'}}>
      <table className="text-xs border-separate border-spacing-0" style={{width:'max-content',minWidth:'100%'}}>
        <thead data-tour="groups" className="sticky top-0 z-20">
          <tr>{groups.map(g=><th key={g.id} colSpan={g.visible.length} className="bg-[#dae8f4] border-b border-r border-slate-300 px-2 py-2 text-center font-semibold" style={g.columns.length===1?sticky(g.columns[0]):{}}>
            {g.columns.length>1?<button className="flex items-center justify-center gap-2 mx-auto" aria-label={`${g.columns.slice(1).some(c=>keys.includes(c.key))?'Свернуть':'Раскрыть'} ${g.label}`} onClick={()=>toggleGroup(g)}>
              <span className="inline-flex items-center justify-center h-4 w-4 rounded border border-slate-500">{g.columns.slice(1).some(c=>keys.includes(c.key))?'−':'+'}</span>{g.label}</button>:g.label}
          </th>)}</tr>
          <tr>{visibleCols.map(c=><th key={c.key} className="bg-[#edf3f9] border-b border-r border-slate-300 px-2 py-2 font-medium text-center" style={{minWidth:c.type==='image'?56:c.type==='text'?150:132,maxWidth:190,...sticky(c)}}>
            <button className="w-full whitespace-normal" onClick={()=>c.type!=='image'&&setSort(s=>({key:c.key,dir:s.key===c.key?-s.dir:-1}))}>{c.label}{sort.key===c.key?(sort.dir===1?' ↑':' ↓'):''}</button>
          </th>)}</tr>
          {filtersOpen&&<tr>{visibleCols.map(c=><th key={c.key} className="bg-slate-50 border-b px-1 py-1" style={sticky(c)}>{c.type!=='image'&&<input aria-label={`Фильтр ${c.groupLabel} ${c.label}`} value={filters[c.key]||''} onChange={e=>setFilters({...filters,[c.key]:e.target.value})} className="border rounded w-full min-w-0 px-1 py-1" placeholder="Фильтр"/>}</th>)}</tr>}
        </thead>
        <tbody>
          {[...(data.total?[enrichRow(data.total)]:[]),...(filteredTotal?[filteredTotal]:[]),...filtered.map(enrichRow)].map((row,i)=><tr key={row.sku==='total'?'total':row.sku==='filtered_total'?'filtered_total':`${row.marketplace||''}:${row.account_id||''}:${row.sku}`} className={`${i===0?'font-semibold':row.sku==='filtered_total'?'font-semibold bg-sky-50':'hover:bg-slate-50'}`}>
            {visibleCols.map(c=><td key={c.key} onClick={()=>row.sku!=='total'&&row.sku!=='filtered_total'&&openDrilldown(row,colToBucket(c.key,row))} title={c.key==='offer_id'?`${row.title||''} · SKU ${row.sku}${row.data_status_reason?` · ${row.data_status_reason}`:''}`:missingCellTitle(row,c.key)}
              className={`border-b border-r border-slate-200 px-2 py-2 tabular-nums whitespace-nowrap ${row.sku!=='total'&&row.sku!=='filtered_total'?'cursor-pointer':''} ${i===0?'bg-[#eaf1f7]':row.sku==='filtered_total'?'bg-sky-50':row.sku==='unallocated'?'bg-amber-50':c.key==='image_url'||c.key==='offer_id'?'bg-white':''} ${c.type==='text'?'text-left':'text-right'} ${typeof row[c.key]==='number'&&row[c.key]<0?'text-red-700':''}`}
              style={sticky(c)}>{cell(row,c)}</td>)}
          </tr>)}
        </tbody>
      </table>
    </div>
    <p className="text-xs text-[var(--color-on-surface-variant)]">Итого — весь выбранный период; поиск и фильтры меняют список артикулов. Скрытие столбцов не меняет расчёты. Выбранный вид сохраняется в этом браузере.</p>
    {data.items?.some(r=>r.revenue_excludes_eaeu)&&<p className="text-xs text-slate-600">Ozon: выручка из начислений без ЕАЭС; ЕАЭС нетто учитывается отдельно. Маржинальность рассчитывается от этой выручки плюс ЕАЭС нетто. Предельная цена не восстановлена.</p>}
    {data.items?.some(r=>r.sku_profit_status==='preliminary')&&<p role="status" className="text-xs text-amber-800">≈ Прибыль SKU и выборки предварительная, пока реклама не распределена полностью. Общий итог магазина учитывает нераспределённый расход.</p>}
    <p className="text-xs text-[var(--color-on-surface-variant)]">В строке «Расходы без привязки» показаны общие суммы за период. Они не распределяются между SKU. Разница между начислением рекламы и расходом Performance API остаётся в этой строке.</p>
    {drilldown&&<div role="dialog" aria-modal="true" aria-label="Детализация операций" className="fixed inset-0 z-50 bg-black/40 flex items-center justify-center p-4">
      <div className="bg-white rounded-xl max-w-6xl w-full max-h-[85vh] flex flex-col p-4 space-y-3 shadow-xl">
        <div className="flex items-center justify-between gap-2">
          <div>
            <h3 className="font-semibold text-base">{drilldown.row.offer_id} · SKU {drilldown.row.sku}</h3>
            <p className="text-xs text-slate-600 tabular-nums">
              Q={drilldown.row.qty ?? 0} · F={Number(drilldown.row.direct_accruals_f||0).toLocaleString('ru-RU',{maximumFractionDigits:2})} (пересчёт {Number(drilldown.row.recalculation_in_f||0).toLocaleString('ru-RU',{maximumFractionDigits:2})}) · E={Number(drilldown.row.eaeu_net||0).toLocaleString('ru-RU',{maximumFractionDigits:2})} · A={Number(drilldown.row.ad_transferred||0).toLocaleString('ru-RU',{maximumFractionDigits:2})} · C={drilldown.row.cogs!=null?Number(drilldown.row.cogs).toLocaleString('ru-RU',{maximumFractionDigits:2}):'—'} · P={drilldown.row.profit!=null?Number(drilldown.row.profit).toLocaleString('ru-RU',{maximumFractionDigits:2}):`— (предв. ${Number(drilldown.row.preliminary_profit||0).toLocaleString('ru-RU',{maximumFractionDigits:2})})`}
            </p>
          </div>
          <button className={button} onClick={()=>setDrilldown(null)}>Закрыть</button>
        </div>
        <div className="flex flex-wrap gap-1">
          {BUCKET_TABS.map(tab=><button key={tab.id} onClick={()=>openDrilldown(drilldown.row,tab.id)} className={`min-h-[36px] rounded-md px-2.5 py-1 text-xs border transition-colors ${drilldown.bucket===tab.id?'bg-slate-900 text-white border-slate-900':'bg-slate-50 hover:bg-slate-100 border-slate-300'}`}>{tab.label}</button>)}
        </div>
        <div className="overflow-auto flex-1 border rounded-lg">
          {drillLoading ? <p className="p-4 text-sm">Загрузка операций...</p> : (
            <table className="w-full text-xs">
              <thead className="bg-slate-100 sticky top-0"><tr><th className="p-2 text-left">Дата</th><th className="p-2 text-left">Источник</th><th className="p-2 text-left">Номер заказа</th><th className="p-2 text-left">ID операции</th><th className="p-2 text-left">Тип</th><th className="p-2 text-left">Основание привязки</th><th className="p-2 text-right">Вклад в Q</th><th className="p-2 text-right">Сумма</th></tr></thead>
              <tbody>
                {drillOps.map((op,idx)=><tr key={idx} className="border-t"><td className="p-2 tabular-nums whitespace-nowrap">{op.day}</td><td className="p-2 whitespace-nowrap">{op.source}</td><td className="p-2 font-mono whitespace-nowrap">{opOrderId(op)||'—'}</td><td className="p-2 font-mono whitespace-nowrap">{op.operation_id}</td><td className="p-2">{op.operation_type}</td><td className="p-2 text-slate-600">{opAttributionBasis(op)||'—'}</td><td className="p-2 text-right tabular-nums">{op.qty_contribution}</td><td className={`p-2 text-right tabular-nums whitespace-nowrap ${op.amount<0?'text-red-700':''}`}>{Number(op.amount).toLocaleString('ru-RU',{minimumFractionDigits:2,maximumFractionDigits:2})}</td></tr>)}
                {!drillOps.length&&<tr><td colSpan={8} className="p-4 text-center text-slate-500">Первичные операции не найдены</td></tr>}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>}
    <details className="md3-card-elevated p-3 text-xs"><summary className="cursor-pointer font-semibold">Источники и правила расчёта</summary>
      <div className="space-y-1 mt-2">{data.notes?.map(n=><p key={n}>{n}</p>)}
        <p>Обработано операций: {data.operations?.toLocaleString('ru-RU')}. Начислено по исходным операциям: {data.source_net_accrued?.toLocaleString('ru-RU',{maximumFractionDigits:2})} ₽.</p>
        <p>Расходы без привязки: {Object.entries(data.unattributed_costs||{}).map(([k,v])=>`${CATEGORY_LABELS_RU[k]||k}: ${v.toLocaleString('ru-RU',{maximumFractionDigits:2})} ₽`).join('; ')||'нет'}.</p>
        {Object.keys(data.unattributed_breakdown||{}).length>0&&<p>Детализация операций без привязки к SKU: {Object.entries(data.unattributed_breakdown).map(([k,v])=>`${k}: ${v.toLocaleString('ru-RU',{maximumFractionDigits:2})} ₽`).join('; ')}.</p>}
      </div>
    </details>
    {hasOzon&&!data.cis_coverage_complete&&data.cis_missing_days?.length>0&&<p className="rounded-lg bg-amber-50 border border-amber-200 p-3 text-sm">Не загружены отчёты СНГ за {data.cis_missing_days.length} дн. выбранного периода. Итоги учитывают только имеющиеся данные. Сейчас обновлена последняя неделя; выберите её для полного расчёта.</p>}
  </div>;
}
