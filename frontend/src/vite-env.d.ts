/// <reference types="vite/client" />

declare module '*.css'

interface Window {
  _AMapSecurityConfig?: { securityJsCode: string }
}
