import type {ReactNode} from 'react'

const columns = {
  'flows': [['流程名称', '步骤数', '验证状态', '通过率', '更新时间', '操作'], ['auto', 'min(7.3%,72px)', 'min(7.7%,76px)', 'min(7.3%,72px)', 'min(8.1%,80px)', 'min(9.7%,96px)']],
  'fixtures': [['夹具名称', '类型', '触发时机', '被引用', '更新时间', '操作'], ['auto', 'min(8.8%,76px)', 'min(7.9%,68px)', 'min(7%,60px)', 'min(8.8%,76px)', 'min(7.4%,64px)']],
  'envs': [['环境', '网关地址', '健康状态', '用例数', '最近执行', '使用率', '操作'], ['auto', 'min(6.8%,118px)', 'min(4.3%,74px)', 'min(2.9%,50px)', 'min(3.8%,66px)', 'min(6%,104px)', 'min(4.2%,72px)']],
  'suites': [['套件名称', '用例数', '通过率', '最近执行', '执行耗时', '操作'], ['auto', 'min(6.5%,64px)', 'min(8.1%,80px)', 'min(7.7%,76px)', 'min(8.1%,80px)', 'min(9.7%,96px)']],
  'reports': [['报告名称', '结果', '用例数', '通过率', '耗时', '执行时间', '操作'], ['auto', 'min(5.1%,84px)', 'min(4.8%,80px)', 'min(4.6%,76px)', 'min(5.1%,84px)', 'min(5.1%,84px)', 'min(3.4%,56px)']],
  'plans': [['计划', '触发', '环境', '状态', '结果', '操作'], ['auto', 'min(8.2%,84px)', 'min(7.8%,80px)', 'min(7.4%,76px)', 'min(7.4%,76px)', 'min(9.3%,96px)']],
  'coverage': [['接口', '所属服务', '用例数', '参数覆盖', '异常路径', '整体覆盖'], ['auto', 'min(7.6%,110px)', 'min(6.6%,96px)', 'min(6.6%,96px)', 'min(6.6%,96px)', 'min(12.5%,180px)']],
  'report-detail': [['#', '用例', '所属套件', '结果', '耗时', '断言', '操作'], ['min(3.1%,48px)', 'auto', 'min(7.2%,112px)', 'min(4.9%,76px)', 'min(4.9%,76px)', 'min(4.4%,68px)', 'min(3.6%,56px)']],
}

export function Table({view,children,empty}: {view:keyof typeof columns;children:ReactNode;empty?:string}) {
  const [labels,widths] = columns[view]
  return <div className="table-wrap table-wrap--pad"><table className="table">
    <colgroup>{widths.map((width,i) => <col key={i} style={{width}} />)}</colgroup>
    <thead><tr>{labels.map(label => <th key={label} style={label === '操作' ? {textAlign:'right'} : undefined}>{label}</th>)}</tr></thead>
    <tbody>{children}</tbody>
  </table>{empty && <div className="empty-note">{empty}</div>}</div>
}
export function Stat({label,value,unit,foot}: {label:string;value:ReactNode;unit?:string;foot:ReactNode}) {
  return <div className="stat"><div className="stat__label">{label}</div><div className="stat__value">{value}<small>{unit}</small></div><div className="stat__foot">{foot}</div></div>
}
export function Bar({value}: {value: string}) {
  return <div className="row"><div className="bar" style={{flex:1}}><i style={{width:value === '—' ? 0 : value}} /></div><span className="small nums">{value}</span></div>
}
