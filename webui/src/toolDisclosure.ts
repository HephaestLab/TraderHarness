import { toolLabel } from './locale';

export type EvidenceTable = { columns: string[]; rows: string[][] };
export const record = (v: unknown): Record<string, unknown> => v && typeof v === 'object' && !Array.isArray(v) ? v as Record<string,unknown> : {};
const scalar = (v: unknown): string => v == null ? '未提供' : typeof v === 'object' ? '' : String(v);
const str = (v: unknown) => typeof v === 'string' ? v : '';
const labels:Record<string,string> = {
  stock_code:'证券', code:'证券', name:'名称', sector:'板块', as_of:'数据截至', date:'日期',
  title:'标题', content:'内容', time:'发布时间', display_time:'发布时间', evidence_id:'证据编号',
  open:'开盘', high:'最高', low:'最低', close:'收盘', last_close:'最近收盘', last_price:'价格',
  volume:'成交量', amount:'成交额', quantity:'数量', price:'成交价', total_cost:'买入总成本', net_income:'卖出净收入', pnl:'已实现盈亏', remaining_cash:'剩余现金', count:'记录数',
  change_pct:'涨跌幅 %', avg_change_pct:'平均涨跌 %', change_5d_pct:'5 日涨跌 %', change_20d_pct:'20 日涨跌 %',
  return_5d_pct:'5 日收益 %', return_20d_pct:'20 日收益 %', up_ratio_5d_pct:'5 日上涨占比 %',
  revenue_pct:'收入占比', gross_margin:'毛利率', revenue_100m_cny:'收入（亿元）', type:'分类',
  pe_ttm:'市盈率 TTM', pb:'市净率', ps_ttm:'市销率 TTM', turnover_rate:'换手率',
  pb_mrq:'市净率', turn:'换手率 %', tradestatus:'交易状态', isST:'是否 ST',
  total_market_cap:'总市值', circulating_market_cap:'流通市值', industry:'行业', market:'市场',
  observations:'观测数', reason:'原因', status:'状态', success:'完成', cash:'现金', total_value:'总资产',
};
export function evidenceTable(value: unknown): EvidenceTable | undefined {
  const list = (Array.isArray(value) ? value : []).filter(x=>x && typeof x==='object').map(record);
  if (!list.length) return undefined;
  const keys = [...new Set(list.flatMap(x=>Object.keys(x)))].filter(k=>labels[k] && list.some(x=>x[k] != null && typeof x[k] !== 'object')).slice(0,8);
  if (!keys.length) return undefined;
  return {columns:keys.map(k=>labels[k]),rows:list.slice(0,12).map(x=>keys.map(k=>scalar(x[k])))};
}
export function describeTool(name:string, args:Record<string,unknown>, raw:unknown): {title:string;detail:string;facts:{label:string;value:string}[];table?:EvidenceTable} {
  let parsed=raw;
  if(typeof raw==='string'){try{parsed=JSON.parse(raw);}catch{/* Preserve unstructured output below. */}}
  const result=record(parsed), code=str(args.stock_code ?? result.stock_code), label=toolLabel(name).replace(/（[^）]+）/g,'');
  const failure=result.success===false || !!result.error;
  let title=`${label}${code ? ` · ${code}`:''}${failure ? ' · 未完成（返回失败）':''}`;
  let detail=str(result.error ?? result.summary ?? result.message ?? result.hint ?? result.reason ?? result.content);
  let table:EvidenceTable|undefined;
  const facts:{label:string;value:string}[]=[];
  if(name==='place_order'){
    const action=args.action==='buy'?'买入':args.action==='sell'?'卖出':'交易';
    const filled=!failure && result.success===true && Number(result.quantity)>0 && Number(result.price)>0;
    title=`${action}${filled?'已成交':failure?'未成交':'请求 · 等待成交确认'}${code?` · ${code}`:''}`;
    detail=[failure?str(result.error):filled?`环境确认成交 ${scalar(result.quantity)} 股，成交价 ${scalar(result.price)}。`:'尚无有效成交回执。',args.reasoning?`交易理由：${str(args.reasoning)}`:'交易理由未保存。'].join('\n');
    if(result.warning)facts.push({label:'执行警告',value:str(result.warning)});
    const card=record(args.decision_card);
    for(const [key,caption] of [['theme','交易主题'],['theme_logic','受益逻辑'],['counter_evidence','主要反证'],['invalidation','失效条件']]){
      if(typeof card[key]==='string' && card[key])facts.push({label:caption,value:str(card[key])});
    }
    for(const [key,caption] of [['entry_reason','入场依据'],['exit_condition','退出条件'],['original_structural_stop','原始止损价']]){
      if(args[key]!=null)facts.push({label:caption,value:scalar(args[key])});
    }
  }
  if(args.days != null)facts.push({label:'查询范围',value:`近 ${args.days} 天`});
  if(args.keyword || args.sector)facts.push({label:'检索条件',value:str(args.keyword ?? args.sector)});
  if(!failure){
    if(name.includes('news') || name.includes('announcement')){
      const rows=result.news ?? result.announcements; const count=result.count ?? (Array.isArray(rows)?rows.length:undefined);
      detail=count===0 ? '本次查询返回 0 条。不能据此证明市场没有消息，请结合数据覆盖和筛选条件判断。' : count!=null ? `检索到 ${count} 条${name.includes('announcement')?'公告':'新闻'}，以下是已保存的可见内容。` : detail;
      table=evidenceTable(rows);
    }else if(name==='get_narrative_market_overview'){
      detail=`统计 ${scalar(result.total_stocks)} 只证券：上涨 ${scalar(result.up_count)}，下跌 ${scalar(result.down_count)}。板块排名是量价证据，尚不构成主线或买入结论。`;
      table=evidenceTable(result.top_sectors);
    }else if(name==='get_narrative_sector_summary'){
      title=`研究${str(args.sector ?? result.sector)}板块`;
      detail=`覆盖 ${scalar(result.stock_count)} 只证券，5 日涨跌 ${scalar(result.change_5d_pct)}%。以下是量价领先候选，是否符合策略仍需 Agent 判断。`;
      table=evidenceTable(result.leaders);
    }else if(name==='get_business_segments'){
      detail=str(record(result.data_quality).detail) || `核对 ${code} 的主营业务与收入构成，判断是否与主题直接相关。`;
      table=evidenceTable(result.segments);
    }else if(name==='get_stock_info'){
      detail=[result.name,result.stock_code,result.industry,result.market].filter(Boolean).join(' · ');
    }else if(name==='add_watchlist'){
      title=`加入观察 · ${code}`; detail=str(result.reason ?? args.reason) || '已登记观察对象；观察不等于下单。';
    }else if(name==='finish_day' || name==='complete_phase'){
      title=name==='finish_day'?'收盘结论':'阶段判断';detail=str(result.summary ?? args.summary ?? args.reasoning) || detail;
    }else if(name==='execute_code'){
      title='核对量价研究结果';table=evidenceTable(result.result);
      detail=table ? `计算结果已返回 ${Array.isArray(result.result)?result.result.length:0} 个研究对象。注意每行“数据截至”，历史数据不能代表当前行情。` : str(result.stdout ?? result.output) || '计算已返回；本条没有可转换为表格的结果，完整输出保留在原始记录中。';
    }else{
      table=evidenceTable(result.bars ?? result.klines ?? result.data ?? result.items ?? result.positions ?? result.watchlist);
    }
  }
  const source=record(result.data_quality);
  if(source.detail)facts.push({label:'数据说明',value:str(source.detail)});
  if(result._truncation)facts.push({label:'披露范围',value:'给 Agent 的返回曾被截短；请展开原文核对实际可见范围。'});
  for(const [key,val] of Object.entries(result)){
    if(labels[key] && !['success','content','summary','reason','count'].includes(key) && val!=null && typeof val!=='object'){
      const statusNames:Record<string,string>={day_complete:'当日已完成',phase_complete:'阶段已完成'};
      facts.push({label:labels[key],value:key==='status' ? statusNames[scalar(val)] ?? scalar(val) : scalar(val)});
    }
  }
  if(!detail)detail=facts.length ? facts.map(x=>`${x.label}：${x.value}`).join(' · ') : table ? `返回 ${table.rows.length} 条可展示记录。` : typeof parsed==='string' ? parsed : raw===undefined ? '尚未收到工具返回，不能确认本次操作结果。' : '操作回执已保存，本条没有文字结论或可展示的数据字段。';
  return {title,detail,facts,table};
}
