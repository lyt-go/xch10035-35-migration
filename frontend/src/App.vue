<template>
  <div class="app-shell">
    <aside class="app-side">
      <h1 class="app-title">古树名木保护管理系统</h1>
      <nav class="nav-list">
        <RouterLink v-for="item in navItems" :key="item.path" :to="item.path" class="nav-item">
          {{ item.label }}
        </RouterLink>
      </nav>
    </aside>
    <main class="app-main">
      <header class="app-head">
        <span class="head-desc">古树保护工程师、巡护技师和养护专员共同管理古树名木保护信息，记录生长监测数据，制定养护方案后按规程编制保护档案。</span>
      </header>
      <RouterView :key="$route.path" />
    </main>
  </div>
</template>

<script setup lang="ts">
const navItems = [{ label: "运营概览", path: "/" }, { label: "铭牌换号迁移", path: "/plaque-migration" }, { label: "古树登记", path: "/tree_register" }, { label: "生长监测", path: "/growth_monitor" }, { label: "土壤检测", path: "/soil_test" }, { label: "养护方案", path: "/conserve_plan" }, { label: "病虫害防治", path: "/pest_control" }, { label: "空洞探测", path: "/cavity_detect" }, { label: "修剪记录", path: "/pruning_record" }, { label: "支撑加固", path: "/support_install" }, { label: "根系保护", path: "/root_protect" }, { label: "树干测量", path: "/trunk_measure" }, { label: "叶片分析", path: "/leaf_analysis" }, { label: "灌溉记录", path: "/irrigation_log" }, { label: "铭牌管理", path: "/heritage_sign" }, { label: "光照条件", path: "/light_condition" }, { label: "风险评估", path: "/risk_assess" }, { label: "施肥方案", path: "/fertilizer_plan" }, { label: "周边环境", path: "/surround_env" }, { label: "繁殖培育", path: "/propagation" }, { label: "应急救护", path: "/emergency_rescue" }, { label: "保护档案", path: "/archive_report" }]
</script>
