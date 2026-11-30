import { describe, expect, it, vi } from 'vitest'
import { adminKnowledgeApi, unwrapKnowledge } from '@/api/adminKnowledge'
import api from '@/api'

vi.mock('@/api', () => ({
  default: {
    get: vi.fn(),
    patch: vi.fn(),
  },
}))

describe('adminKnowledgeApi', () => {
  it('requests course list and catalog endpoints', () => {
    adminKnowledgeApi.listCourses()
    expect(api.get).toHaveBeenCalledWith('/admin/knowledge/courses')

    adminKnowledgeApi.getCourseCatalog('course-1')
    expect(api.get).toHaveBeenCalledWith('/admin/knowledge/courses/course-1/catalog', { params: {} })

    adminKnowledgeApi.getCourseCatalog('course-1', 'version-1')
    expect(api.get).toHaveBeenCalledWith('/admin/knowledge/courses/course-1/catalog', { params: { version_id: 'version-1' } })
  })

  it('patches a knowledge point', () => {
    adminKnowledgeApi.updatePoint('point-1', { name: '新名称', status: 'inactive' })
    expect(api.patch).toHaveBeenCalledWith('/admin/knowledge/points/point-1', { name: '新名称', status: 'inactive' })
  })

  it('unwraps standard envelope and returns payload data', () => {
    expect(unwrapKnowledge({ data: { code: 0, data: { courses: [] } } })).toEqual({ courses: [] })
    expect(unwrapKnowledge({ data: { data: { ok: true } } })).toEqual({ ok: true })
  })

  it('throws on error envelope with chinese message', () => {
    expect(() => unwrapKnowledge({ data: { code: 422, message: '保存失败' } })).toThrow('保存失败')
  })
})