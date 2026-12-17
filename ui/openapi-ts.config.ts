import { defineConfig } from '@hey-api/openapi-ts'

// Only the event payload schemas are generated as zod: they are the one untrusted boundary
// (SSE text) the generated API types do not cover.
export default defineConfig({
  input: '../build/openapi.json',
  output: { path: 'src/api', fileName: { name: 'events.zod', suffix: null }, clean: false },
  parser: {
    filters: {
      operations: { exclude: ['/.*/'] },
      schemas: { include: ['EventEnvelope', 'JobChanged', 'SettingsChanged', 'UpdateChanged', 'NoticesChanged', 'JobStatus'] },
    },
  },
  plugins: [{ name: 'zod', compatibilityVersion: 4, definitions: true, requests: false, responses: false }],
})
