import type { EndpointParameter, Schema } from '../types'

export type EditableBodyField = {
  id: string
  name: string
  required: boolean
  type: string
  value: string
  suggestedValue?: unknown
  description: string
  schema: Schema
}

export type EditableParameter = EditableBodyField & { location: string }

export type RequestBodyField = {
  name: string
  path: string
  depth: number
  type: string
  required: boolean
  constraints: string[]
  description: string
}

export const editorTypes: Record<string, string> = {
  string: '文本',
  integer: '整数',
  number: '数字',
  boolean: '布尔值',
  object: '对象',
  array: '数组',
}

export function parameterKey(parameter: EndpointParameter) {
  return `${parameter.in}:${parameter.name}`
}

export function editorValuePlaceholder(type: string) {
  if (type === 'boolean') return 'true 或 false'
  if (type === 'object' || type === 'array') return `输入 JSON ${editorTypes[type]}`
  return `输入${editorTypes[type] || '值'}`
}

export function mergeAllOfSchema(schema?: Schema): Schema {
  if (!schema) return {}
  const { allOf = [], ...local } = schema
  let merged: Schema = local
  for (const branch of allOf) {
    const inherited = mergeAllOfSchema(branch)
    const inheritedProperties = inherited.properties || {}
    const localProperties = merged.properties || {}
    const required = Array.from(new Set([...(inherited.required || []), ...(merged.required || [])]))
    merged = {
      ...inherited,
      ...merged,
      properties: { ...inheritedProperties, ...localProperties },
    }
    if (required.length) merged.required = required
    if (!Object.keys(merged.properties || {}).length) delete merged.properties
  }
  return merged
}

export function preferredSchema(schema?: Schema): Schema {
  const merged = mergeAllOfSchema(schema)
  const alternatives = [...(merged.anyOf || []), ...(merged.oneOf || [])]
  const alternative = alternatives.find((item) => item.type !== 'null') || alternatives[0]
  if (!alternative) return merged
  const result = { ...merged, ...mergeAllOfSchema(alternative) }
  delete result.anyOf
  delete result.oneOf
  return result
}

export function schemaType(schema?: Schema) {
  const preferred = preferredSchema(schema)
  return preferred.type || (preferred.properties ? 'object' : 'string')
}

export function coerceEditorValue(value: string, type: string): unknown {
  if (type === 'integer' || type === 'number') {
    const parsed = Number(value)
    if (!value.trim() || !Number.isFinite(parsed) || (type === 'integer' && !Number.isInteger(parsed))) {
      throw new Error(`「${value}」不是有效的${type === 'integer' ? '整数' : '数字'}`)
    }
    return parsed
  }
  if (type === 'boolean') {
    if (value.toLowerCase() === 'true') return true
    if (value.toLowerCase() === 'false') return false
    throw new Error('布尔值仅支持 true 或 false')
  }
  if (type === 'object' || type === 'array') {
    try {
      const parsed = JSON.parse(value)
      if ((type === 'object' && (parsed === null || Array.isArray(parsed) || typeof parsed !== 'object')) || (type === 'array' && !Array.isArray(parsed))) {
        throw new Error('类型不匹配')
      }
      return parsed
    } catch {
      throw new Error(`${type === 'object' ? '对象' : '数组'}参数必须是有效 JSON`)
    }
  }
  return value
}

export function generationFieldValue(item: EditableBodyField): unknown {
  if (item.value === '' && item.suggestedValue !== undefined && item.type === schemaType(item.schema)) {
    return item.suggestedValue
  }
  return coerceEditorValue(item.value, item.type)
}

export function initialParameterValues(parameters: EndpointParameter[]) {
  return parameters.reduce<Record<string, string>>((values, parameter) => {
    const value = parameter.in === 'query' && !parameter.required
      ? preferredSchema(parameter.schema).default
      : parameter.example !== undefined ? parameter.example : schemaExample(parameter.schema)
    values[parameterKey(parameter)] = value === null || value === undefined ? '' : String(value)
    return values
  }, {})
}

export function parameterLocationLabel(location: string) {
  return ({ path: 'Path 参数', query: 'Query 参数', header: 'Header 参数', cookie: 'Cookie 参数' } as Record<string, string>)[location] || location
}

export function parameterPlaceholder(parameter: EndpointParameter) {
  const schema = preferredSchema(parameter.schema)
  if (schema.example !== undefined) return String(schema.example)
  if (schema.default != null && schema.default !== '') return String(schema.default)
  if (parameter.in === 'query' && !parameter.required) return '留空使用接口默认行为'
  if (schema.enum?.length) return `可选值：${schema.enum.join(' / ')}`
  return schema.type ? `${schema.type}${schema.format ? ` · ${schema.format}` : ''}` : '输入参数值'
}

export function schemaHint(schema?: Schema) {
  const preferred = preferredSchema(schema)
  return [preferred.type, preferred.format].filter(Boolean).join(' · ')
}

export function schemaDisplayType(schema?: Schema): string {
  const value = preferredSchema(schema)
  if (value.type === 'array') return `array<${schemaDisplayType(value.items)}>`
  const kind = value.type || (value.properties ? 'object' : 'unknown')
  return value.format ? `${kind}(${value.format})` : kind
}

export function schemaConstraintLabels(schema?: Schema) {
  const merged = mergeAllOfSchema(schema)
  const value = preferredSchema(schema)
  const labels: string[] = []
  if (value.enum?.length) labels.push(`枚举：${value.enum.map((item) => String(item)).join(' / ')}`)
  if (value.const !== undefined) labels.push(`固定值：${String(value.const)}`)
  if (value.minLength !== undefined) labels.push(`长度 ≥ ${value.minLength}`)
  if (value.maxLength !== undefined) labels.push(`长度 ≤ ${value.maxLength}`)
  if (value.pattern) labels.push(`正则：${value.pattern}`)
  if (typeof value.exclusiveMinimum === 'number') labels.push(`数值 > ${value.exclusiveMinimum}`)
  else if (value.minimum !== undefined) labels.push(`${value.exclusiveMinimum === true ? '>' : '≥'} ${value.minimum}`)
  if (typeof value.exclusiveMaximum === 'number') labels.push(`数值 < ${value.exclusiveMaximum}`)
  else if (value.maximum !== undefined) labels.push(`${value.exclusiveMaximum === true ? '<' : '≤'} ${value.maximum}`)
  if (value.multipleOf !== undefined) labels.push(`倍数：${value.multipleOf}`)
  if (value.minItems !== undefined) labels.push(`元素数 ≥ ${value.minItems}`)
  if (value.maxItems !== undefined) labels.push(`元素数 ≤ ${value.maxItems}`)
  if (value.uniqueItems) labels.push('元素不可重复')
  if (merged.nullable || merged.anyOf?.some((item) => item.type === 'null') || merged.oneOf?.some((item) => item.type === 'null')) labels.push('可为空')
  if (value.readOnly) labels.push('只读')
  if (value.writeOnly) labels.push('仅写入')
  if (value.default !== undefined) labels.push(`默认：${String(value.default)}`)
  return labels
}

export function requestBodyFields(schema?: Schema) {
  const fields: RequestBodyField[] = []
  const visit = (current: Schema | undefined, prefix: string, depth: number) => {
    if (depth > 10) return
    const objectSchema = preferredSchema(current)
    const required = new Set(objectSchema.required || [])
    for (const [name, rawField] of Object.entries(objectSchema.properties || {})) {
      const field = preferredSchema(rawField)
      const path = prefix ? `${prefix}.${name}` : name
      fields.push({
        name: path,
        path,
        depth,
        type: schemaDisplayType(rawField),
        required: required.has(name),
        constraints: schemaConstraintLabels(rawField),
        description: field.description || '',
      })
      if (field.properties) visit(field, path, depth + 1)
      if (field.type === 'array') {
        const items = preferredSchema(field.items)
        if (items.properties) visit(items, `${path}[]`, depth + 1)
      }
    }
  }
  const root = preferredSchema(schema)
  if (root.type === 'array') {
    const items = preferredSchema(root.items)
    if (items.properties) visit(items, 'items[]', 0)
  } else {
    visit(root, '', 0)
  }
  return fields
}

export function parseBodyObject(value: string): Record<string, unknown> | null {
  try {
    const parsed = JSON.parse(value)
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
      ? parsed as Record<string, unknown>
      : null
  } catch {
    return null
  }
}

export function schemaExample(rawSchema?: Schema, depth = 0): unknown {
  if (!rawSchema || depth > 8) return null
  const schema = preferredSchema(rawSchema)
  if (schema.example !== undefined) return schema.example
  if (schema.default !== undefined) return schema.default
  if (schema.const !== undefined) return schema.const
  if (schema.enum?.length) return schema.enum[0]
  if (schema.type === 'object' || schema.properties) {
    return Object.fromEntries(Object.entries(schema.properties || {}).map(([key, value]) => [key, schemaExample(value, depth + 1)]))
  }
  if (schema.type === 'array') return schema.items ? [schemaExample(schema.items, depth + 1)] : []
  if (schema.type === 'boolean') return false
  if (schema.type === 'integer' || schema.type === 'number') {
    const minimum = typeof schema.minimum === 'number' ? schema.minimum : undefined
    const maximum = typeof schema.maximum === 'number' ? schema.maximum : undefined
    return minimum ?? (maximum !== undefined && maximum < 1 ? maximum : 1)
  }
  if (schema.type === 'string') return schema.minLength && schema.minLength > 1 ? 'test'.padEnd(Math.min(schema.minLength, 20), 'x') : 'string'
  return null
}

export function formatJson(value: unknown) {
  if (value === undefined) return ''
  if (typeof value === 'string') return value
  return JSON.stringify(value, null, 2) || ''
}
