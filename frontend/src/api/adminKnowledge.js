import api from './index'

export const adminKnowledgeApi = {
  listCourses: () => api.get('/admin/knowledge/courses'),
  getCourseCatalog: (courseId, versionId) =>
    api.get(`/admin/knowledge/courses/${courseId}/catalog`, {
      params: versionId ? { version_id: versionId } : {},
    }),
  updatePoint: (pointId, payload) => api.patch(`/admin/knowledge/points/${pointId}`, payload),
}

export function unwrapKnowledge(resp) {
  const body = resp?.data
  if (body && (body.code === 0 || body.code === undefined)) {
    return body.data ?? body
  }
  const detail = body?.detail
  const message =
    (typeof detail === 'string' && detail) ||
    detail?.message ||
    (Array.isArray(detail) && detail[0]?.msg) ||
    body?.message ||
    '请求失败'
  throw new Error(message)
}
