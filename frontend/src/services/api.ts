import axios from 'axios'
import type { TripFormData, TripPlanResponse, WorkflowProgressEvent } from '@/types'

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000'

const apiClient = axios.create({
  baseURL: API_BASE_URL,
  timeout: 180000,
  headers: { 'Content-Type': 'application/json' }
})

apiClient.interceptors.response.use(
  response => response,
  error => Promise.reject(error)
)

export async function generateTripPlan(formData: TripFormData): Promise<TripPlanResponse> {
  try {
    const response = await apiClient.post<TripPlanResponse>('/api/trip/plan', formData)
    return response.data
  } catch (error: any) {
    throw new Error(error.response?.data?.detail || error.message || '生成旅行计划失败')
  }
}

/** 使用 SSE POST 流接收 LangGraph 的真实节点进度。 */
export async function generateTripPlanStream(
  formData: TripFormData,
  onProgress: (event: WorkflowProgressEvent) => void
): Promise<TripPlanResponse> {
  const response = await fetch(`${API_BASE_URL}/api/trip/plan/stream`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(formData)
  })

  if (!response.ok) {
    let detail = `请求失败（HTTP ${response.status}）`
    try {
      const payload = await response.json()
      detail = payload.detail || detail
    } catch {
      // 保留 HTTP 状态信息。
    }
    throw new Error(detail)
  }
  if (!response.body) {
    return generateTripPlan(formData)
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder('utf-8')
  let buffer = ''
  let completed: TripPlanResponse | null = null

  const consumeBlock = (block: string) => {
    const dataText = block
      .split('\n')
      .filter(line => line.startsWith('data:'))
      .map(line => line.slice(5).trimStart())
      .join('\n')
    if (!dataText) return

    const event = JSON.parse(dataText) as WorkflowProgressEvent
    onProgress(event)
    if (event.event === 'error') {
      throw new Error(event.message || '旅行规划工作流执行失败')
    }
    if (event.event === 'completed' && event.data) {
      completed = {
        success: true,
        message: event.status === 'degraded' ? '旅行计划已生成，但存在降级警告' : '旅行计划生成成功',
        data: event.data,
        trip_id: event.trip_id,
        status: event.status || 'completed',
        warnings: event.data.warnings || event.warnings || []
      }
    }
  }

  while (true) {
    const { value, done } = await reader.read()
    buffer += decoder.decode(value || new Uint8Array(), { stream: !done }).replace(/\r\n/g, '\n')
    let boundary = buffer.indexOf('\n\n')
    while (boundary >= 0) {
      consumeBlock(buffer.slice(0, boundary))
      buffer = buffer.slice(boundary + 2)
      boundary = buffer.indexOf('\n\n')
    }
    if (done) break
  }
  if (buffer.trim()) consumeBlock(buffer)
  if (!completed) throw new Error('连接已结束，但没有收到最终旅行计划')
  return completed
}

export async function healthCheck(): Promise<any> {
  const response = await apiClient.get('/health')
  return response.data
}

export default apiClient

export async function saveTripVersion(tripId: string, plan: import('@/types').TripPlan, note = ''): Promise<any> {
  try {
    const response = await apiClient.post(`/api/trip/${tripId}/versions`, { plan, note })
    return response.data
  } catch (error: any) {
    throw new Error(error.response?.data?.detail || error.message || '保存行程版本失败')
  }
}

export async function recordTripFeedback(payload: {
  user_id: string
  trip_id?: string
  rating: number
  comment?: string
  liked_preferences?: string[]
  disliked_preferences?: string[]
}): Promise<void> {
  try {
    await apiClient.post('/api/memory/feedback', payload)
  } catch (error: any) {
    throw new Error(error.response?.data?.detail || error.message || '保存反馈失败')
  }
}
