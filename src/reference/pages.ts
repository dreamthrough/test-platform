import type { PageKey } from '../types'

export const navPages: {key: PageKey; group: string; title: string; icon: string; desc: string}[] = [
  { key: 'projects', group: '测试工作台', title: '项目大厅', icon: 'grid', desc: '按业务线与项目完全隔离接口、用例、环境与报告，一览各业务线质量健康度' },
  { key: 'overview', group: '测试工作台', title: '测试概览', icon: 'gauge', desc: '查看接口用例执行趋势、结果分布与环境表现' },
  { key: 'coverage', group: '测试工作台', title: '接口覆盖率', icon: 'donut', desc: '按接口维度统计用例覆盖情况，未覆盖接口会优先出现在建议列表' },
  { key: 'interfaces', group: '接口资产', title: '接口管理', icon: 'api', desc: '集中管理接口定义、调试请求、关联用例与依赖' },
  { key: 'dependencies', group: '接口资产', title: '依赖图谱', icon: 'graph', desc: '识别接口之间的调用顺序与数据传递，用于自动串联业务流程与判断阻塞' },
  { key: 'spec', group: '接口资产', title: '测试规范', icon: 'shield', desc: '定义生成与编写用例时必须遵守的断言、命名和数据规范' },
  { key: 'ui_pages', group: 'UI 自动化', title: '页面管理', icon: 'grid', desc: '统一维护 UI 自动化页面对象、URL 路径、元素统计与新建/编辑/删除管理' },
  { key: 'ui_automation', group: 'UI 自动化', title: '元素管理', icon: 'globe', desc: '按所属页面集中管理 Playwright 元素定位方法、定位参数、备选定位器自愈与增删改' },
  { key: 'ui_cases', group: 'UI 自动化', title: 'UI 测试用例', icon: 'list', desc: '用自然语言生成或编辑 Playwright UI 步骤用例，支持一键执行无头浏览器测试' },
  { key: 'ui_reports', group: 'UI 自动化', title: 'UI 测试报告', icon: 'report', desc: '查看 Playwright UI 自动化逐步执行结果、截图证据、自愈记录与一键转缺陷' },
  { key: 'cases', group: '用例编排', title: '测试用例', icon: 'list', desc: '管理已保存用例，验证状态以实际执行结果为准' },
  { key: 'flows', group: '用例编排', title: '业务流程', icon: 'flow', desc: '把多个接口用例按顺序编排成业务流程，前一步的响应可提取为后一步的入参' },
  { key: 'datasets', group: '用例编排', title: '测试夹具', icon: 'db', desc: '用例执行前后的数据准备与回收，保证用例可重复执行、互不影响' },
  { key: 'environment', group: '执行分析', title: '测试环境', icon: 'globe', desc: '管理执行时使用的环境、网关与变量集，所有用例按所选环境注入参数' },
  { key: 'suites', group: '执行分析', title: '测试套件', icon: 'suite', desc: '把用例与业务流程组合成套件，套件是执行计划与门禁的最小执行单位' },
  { key: 'plans', group: '执行分析', title: '执行计划', icon: 'clock', desc: '配置什么时候、在哪个环境、跑哪些套件，支持定时、Webhook 与手动触发' },
  { key: 'reports', group: '执行分析', title: '测试报告', icon: 'report', desc: '每次执行都会生成一份报告，记录通过率、失败用例、断言详情与请求响应' },
  { key: 'agent', group: '智能测试', title: '测试 Agent', icon: 'sparkle', desc: '询问项目现状、查看测试结果，或安排一次测试。' },
  { key: 'ai', group: '智能测试', title: '接入 AI', icon: 'magic', desc: '使用本机 Agent 订阅或自带 API Key' },
  { key: 'team', group: '平台管理', title: '项目与团队', icon: 'shield', desc: '管理多项目工作空间、成员角色权限（RBAC）与 CI API Token' },
]
