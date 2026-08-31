// 类型定义

export interface Location {
  longitude: number
  latitude: number
}

export interface Attraction {
  name: string
  address: string
  location: Location
  visit_duration: number
  description: string
  category?: string
  rating?: number
  image_url?: string
  ticket_price?: number
  poi_id?: string
}

export interface Meal {
  type: 'breakfast' | 'lunch' | 'dinner' | 'snack'
  name: string
  address?: string
  location?: Location
  description?: string
  estimated_cost?: number
  poi_id?: string
}

export interface Hotel {
  name: string
  address: string
  location?: Location
  price_range: string
  rating: string
  distance: string
  type: string
  estimated_cost?: number
  poi_id?: string
}

export interface Budget {
  total_attractions: number
  total_hotels: number
  total_meals: number
  total_transportation: number
  total: number
  price_basis?: 'verified' | 'estimated' | 'partial' | 'unknown'
  notes?: string[]
}

export interface RouteInfo {
  distance: number
  duration: number
  route_type: string
  description: string
  origin_name?: string
  destination_name?: string
  provider?: 'amap_mcp' | 'amap_web_api'
  fallback_used?: boolean
}

export interface DataSource {
  provider: string
  kind: string
  query: string
  retrieved_at: string
  item_count: number
}
export interface DayPlan {
  date: string
  day_index: number
  description: string
  transportation: string
  accommodation: string
  hotel?: Hotel
  attractions: Attraction[]
  meals: Meal[]
  route_legs?: RouteInfo[]
}

export interface WeatherInfo {
  date: string
  day_weather: string
  night_weather: string
  day_temp: number
  night_temp: number
  wind_direction: string
  wind_power: string
}

export interface AuditIssue {
  type: string
  severity: 'low' | 'medium' | 'high'
  message: string
  day_index?: number
  suggestion: string
}

export interface AuditReport {
  passed: boolean
  score: number
  issues: AuditIssue[]
  revision_count: number
}

export interface ToolExecutionResult {
  task_id: string
  kind: 'attraction' | 'hotel' | 'weather' | 'knowledge'
  agent_name: string
  provider: 'amap_mcp' | 'elasticsearch'
  tool_name: string
  status: 'success' | 'empty' | 'error'
  item_count: number
  duration_ms: number
  error?: string
}

export interface WorkflowExecutionSummary {
  strategy: string
  supervisor_reasoning: string
  parallel_task_count: number
  memory_profile_used: boolean
  memory_turns_used: number
  tasks: ToolExecutionResult[]
}

export interface TripPlan {
  city: string
  start_date: string
  end_date: string
  days: DayPlan[]
  weather_info: WeatherInfo[]
  overall_suggestions: string
  budget?: Budget
  sources?: DataSource[]
  warnings?: string[]
  audit_report?: AuditReport
  execution_summary?: WorkflowExecutionSummary
}

export interface TripFormData {
  city: string
  start_date: string
  end_date: string
  travel_days: number
  transportation: string
  accommodation: string
  preferences: string[]
  free_text_input: string
  traveler_count: number
  budget_total?: number
  pace: 'relaxed' | 'balanced' | 'intensive'
  user_id?: string
  conversation_id?: string
}

export interface TripPlanResponse {
  success: boolean
  message: string
  data?: TripPlan
  trip_id?: string
  status?: 'completed' | 'degraded' | 'failed'
  warnings?: string[]
}

export interface WorkflowProgressEvent {
  event: 'started' | 'progress' | 'completed' | 'error'
  trip_id: string
  node?: string
  progress?: number
  message: string
  status?: 'completed' | 'degraded' | 'failed'
  warnings?: string[]
  data?: TripPlan
  persisted?: boolean
  tool?: string
  tool_status?: 'success' | 'empty' | 'error'
  item_count?: number
}
