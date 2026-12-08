import { createRouter, createWebHistory } from 'vue-router'

import Overview from '@/views/Overview.vue'
import PlaqueMigrationView from '@/views/PlaqueMigrationView.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    { path: '/plaque-migration', name: 'plaque-migration', component: PlaqueMigrationView },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router
