import {defineConfig} from 'vite'
import {rendererConfig} from '@githubnext/projections-sdk/vite'

export default defineConfig({
  ...rendererConfig({
    view: 'src/view.tsx',
    name: 'access-boundaries',
    title: 'API Access & Isolation Matrix',
    handles: [],
    comparisonModes: ['diff', 'side-by-side', 'animated', 'swipe'],
    capabilities: {
      drawsRelationships: false,
      changesScope: true,
    },
  }),
  esbuild: {jsx: 'automatic'},
})
