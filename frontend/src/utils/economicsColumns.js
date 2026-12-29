// Column contract of the user's two Excel exports: 16 compact / 66 expanded columns.
const c = (key, label, type = 'money') => ({ key, label, type });
const triplet = (key, label) => [c(key+'_unit',label+' на единицу'),c(key,label+', сумма'),c(key+'_pct',label+', процент','percent')];
export const ECONOMICS_GROUPS = [
  {id:'photo',label:'',columns:[c('image_url','Фото','image')]},
  {id:'article',label:'',columns:[c('offer_id','Артикул Продавца','text')]},
  {id:'period',label:'',columns:[c('period','Период','text')]},
  {id:'sales',label:'Продажи',columns:[c('qty','Итого','number'),c('sales_qty','Выкупы','number'),c('returns_qty','Возвраты','number'),c('sales_cis','Продажи (СНГ)','number'),c('self_purchases','Самовыкупы','number')]},
  {id:'price',label:'Цена',columns:[c('revenue_unit','На единицу'),c('revenue','Сумма выручки'),c('revenue_rf','РФ'),c('revenue_cis','СНГ')]},
  {id:'buyer',label:'Оплата покупателя',columns:[c('buyer_revenue_unit','На единицу'),c('buyer_revenue','Оплата покупателя'),c('buyer_rf','РФ'),c('buyer_cis','СНГ')]},
  {id:'bonuses',label:'Баллы ЯМ',columns:[c('bonus_accrued_rub','Начислено баллов'),c('bonus_netted_rub','Зачтено баллов в услугах')]},
  {id:'commission',label:'Комиссия',columns:[c('commission_unit','На единицу'),c('commission','Сумма'),c('commission_pct','Процент','percent'),c('commission_rf','РФ'),c('commission_cis','СНГ')]},
  {id:'cogs',label:'Себестоимость',columns:[c('cogs_unit','На единицу'),c('cogs','Сумма'),c('cogs_pct','Процент','percent')]},
  {id:'costs',label:'Расходы внутри МП',columns:[c('mp_cost_unit','На единицу'),c('mp_cost','Сумма'),c('mp_cost_pct','Процент','percent'),
    ...triplet('logistics','Логистика'),...triplet('reverse_logistics','Обратная логистика'),
    ...triplet('acquiring','Приём и перевод платежей'),...triplet('storage','Хранение'),...triplet('cross_docking','Кросс-докинг'),
    ...triplet('delivery','Услуги доставки'),...triplet('partners','Услуги партнёров'),...triplet('promotion','Продвижение и реклама'),
    ...triplet('fbo','Услуги FBO'),...triplet('other_services','Другие услуги и штрафы'),
    ...triplet('compensation','Компенсации и декомпенсации'),...triplet('other_accruals','Прочие начисления')]},
  {id:'marketing',label:'Маркетинг',columns:[c('marketing_unit','На единицу'),c('marketing','Сумма'),c('marketing_pct','Процент','percent')]},
  {id:'operating',label:'Операционная прибыль',columns:[c('operating_unit','На единицу'),c('operating','Сумма'),c('operating_pct','Операционная маржа','percent')]},
  {id:'external',label:'Расходы вне МП',columns:[c('external_unit','На единицу'),c('external','Сумма'),c('external_pct','Процент','percent')]},
  {id:'tax',label:'Налог',columns:[c('tax_unit','На единицу'),c('tax','Сумма'),c('tax_main','Сумма основного налога'),c('vat','Сумма НДС')]},
  {id:'profit',label:'Чистая Прибыль',columns:[c('profit_unit','На единицу'),c('profit','Сумма'),c('profit_pct','Маржинальность (прибыль / база выручки), %','percent')]},
  {id:'roi',label:'',columns:[c('roi','ROI на себестоимость (прибыль / себестоимость), %','percent')]},
  {id:'abc',label:'ABC',columns:[c('abc','ABC','text')]},
  {id:'v2_breakdown',label:'Расшифровка и статус',columns:[
    c('direct_accruals_f','F (начисления МП)'),
    c('recalculation_in_f','В т.ч. пересчёт'),
    c('eaeu_net','E (ЕАЭС нетто)'),
    c('ad_transferred','A (перенесённая реклама)'),
    c('preliminary_profit','Предварительная прибыль'),
    c('divisor_q','Делитель Q','number'),
    c('completeness_status','Статус полноты','text'),
    c('completeness_reasons_text','Причина неполноты','text'),
    c('eaeu_mode_label','Режим ЕАЭС','text'),
    c('ad_mode_label','Режим рекламы','text'),
    c('tax_mode_label','Налоговый режим','text'),
    c('updated_at_label','Дата обновления','text'),
    c('sku_profit_status_label','Статус прибыли SKU по рекламе','text'),
    c('finance_regime_label','Режим начислений Ozon','text'),
    c('ozon_revenue_basis','Основание выручки Ozon','text'),
    c('margin_revenue_base','База маржинальности, сумма'),
    c('margin_revenue_basis','Основание базы маржинальности','text'),
    c('eaeu_cogs','Себестоимость ЕАЭС'),
  ]},
];
export const ALL_ECONOMICS_COLUMNS = ECONOMICS_GROUPS.flatMap(g=>g.columns.map(col=>({...col,group:g.id,groupLabel:g.label})));
export const COMPACT_ECONOMICS_KEYS = ECONOMICS_GROUPS.flatMap(g=>
  g.id==='sales'?['sales_qty','returns_qty','qty']:[g.columns[0].key]
);
export function loadEconomicsColumns(storage) {
  try {
    const saved = JSON.parse(storage.getItem('economics:columns:v1'));
    if (Array.isArray(saved)) {
      const valid = saved.filter(k=>ALL_ECONOMICS_COLUMNS.some(c=>c.key===k));
      if (valid.length) return [...new Set(['offer_id',...valid])];
    }
  } catch { /* unavailable local storage: use the compact view */ }
  return COMPACT_ECONOMICS_KEYS;
}

