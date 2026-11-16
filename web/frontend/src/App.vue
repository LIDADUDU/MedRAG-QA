<script setup>
import { ref, computed, onMounted, nextTick, watch } from 'vue';
import * as echarts from 'echarts';

// 定义响应式数据
const graphLoading = ref(false);
const graphError = ref('');
const graphData = ref(null);
const graphFullContainer = ref(null); // 添加独立视图的图表容器引用
const currentView = ref('qa')  // 默认进入医学问答（剔除出题后 QA 为主页）; // 'home', 'graph' 或 'knowledge'

// 切换视图的方法
import QAPage from './QAPage.vue'
import GuidelineLibrary from './GuidelineLibrary.vue'
import LoginView from './LoginView.vue'
import SettingsView from './SettingsView.vue'
import AccountDialog from './AccountDialog.vue'
import BrandLogo from './BrandLogo.vue'
import { user, authChecked, fetchMe, logout, isAdmin, isAnonymous } from './auth'

const sidebarOpen = ref(false)
const graphKeyword = ref('')  // 知识图谱独立搜索关键词（解耦出题）
const sidebarCollapsed = ref(false)

const switchView = (view) => {
  // S8-P6：匿名态只允许 QA 页
  if (isAnonymous.value && !user.value && view !== 'qa') return;
  currentView.value = view;
  
  // 切换视图后，等待 DOM 更新完成后初始化对应的图表
  nextTick(() => {
    if (view === 'graph') initGraphFull();
  });
};

// Neo4j连接配置
/* neovisConfig 已移除（~90行死代码，实际用 echarts） */

// 加载状态和进度相关
// loadingStates（出题进度）
// 显示加载提示
// loadingTips+tipTimer
// API 基础URL
const API_BASE_URL = '';
// 移动端适配：API 经 vite proxy 转发，无需硬编码主机名

// 图表配置
const graphOptions = {
  title: {
    text: '',
    left: 'center'
  },
  tooltip: {
    trigger: 'item',
    formatter: function (params) {
      if (params.dataType === 'node') {
        return `${params.data.name}`;
      }
      return `${params.data.source} ${params.data.label || '关联'} ${params.data.target}`;
    }
  },
  series: [{
    type: 'graph',
    layout: 'force',
    data: [],
    links: [],
    categories: [
      { name: '知识点' },
      { name: '疾病' },
      { name: '症状' },
      { name: '药物' }
    ],
    force: {
      repulsion: 3000,
      edgeLength: [120, 300],
      gravity: 0.05,
      layoutAnimation: true,
      friction: 0.6
    },
    zoom: 1.2,
    roam: true,
    nodeScaleRatio: 0.7,
    draggable: true,
    label: {
      show: true,
      position: 'right',
      formatter: function(params) {
        const name = params.data.name;
        return name.length > 8 ? name.substring(0, 8) + '...' : name;
      },
      fontSize: 12,
      color: '#333',
      backgroundColor: 'rgba(255, 255, 255, 0.8)',
      padding: [2, 4],
      borderRadius: 2
    },
    emphasis: {
      focus: 'adjacency',
      lineStyle: {
        width: 4
      },
      label: {
        show: true,
        formatter: function(params) {
          return params.data.name;
        },
        fontSize: 14,
        fontWeight: 'bold',
        backgroundColor: 'rgba(255, 255, 255, 0.9)',
        padding: [4, 8],
        borderRadius: 4
      }
    },
    lineStyle: {
      color: '#64748b',
      curveness: 0.3,
      width: 2,
      opacity: 0.7
    },
    itemStyle: {
      borderWidth: 2,
      borderColor: '#fff',
      shadowBlur: 10,
      shadowColor: 'rgba(0, 0, 0, 0.3)'
    },
    animation: true,
    animationDuration: 1000,
    animationEasingUpdate: 'quinticInOut'
  }]
};

// 初始化图表
// initGraph（home 图表）
// 更新图表数据
// updateGraphData（home 更新）
// 搜索关键词相关的知识图谱
const searchGraphByKeyword = async (query) => {
  if (!query) return;

  graphLoading.value = true;
  graphError.value = '';

  try {
    console.log("开始搜索图谱:", query);
    const response = await fetch(`${API_BASE_URL}/graph/search`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({ keyword: query })
    });

    if (!response.ok) {
      throw new Error('获取图谱数据失败');
    }

    const data = await response.json();
    console.log("获取到图谱数据:", data);

    // 确保数据格式正确
    const nodes = Array.isArray(data.nodes) ? data.nodes : [];
    const links = Array.isArray(data.links) ? data.links : [];

    console.log("处理后的数据:", { nodes, links });

    // 更新图谱数据状态
    if (!graphData.value) {
      // 第一次搜索，直接赋值
      graphData.value = {
        query,
        timestamp: Date.now(),
        nodes,
        links
      };
    } else {
      // 后续搜索，合并数据
      const existingNodes = new Map(graphData.value.nodes.map(node => [node.name, node]));
      const existingLinks = new Set(
        graphData.value.links.map(link => `${link.source}-${link.label}-${link.target}`)
      );

      // 添加新节点
      nodes.forEach(node => {
        if (!existingNodes.has(node.name)) {
          graphData.value.nodes.push(node);
        }
      });

      // 添加新连接
      links.forEach(link => {
        const linkKey = `${link.source}-${link.label}-${link.target}`;
        if (!existingLinks.has(linkKey)) {
          graphData.value.links.push(link);
        }
      });

      // 更新查询关键词
      graphData.value.query = graphData.value.query + '、' + query;
      graphData.value.timestamp = Date.now();
    }

    console.log("更新后的图谱数据状态:", graphData.value);

    if (currentView.value === 'graph') {
      // 更新独立视图图表
      const fullChart = graphFullContainer.value ? echarts.getInstanceByDom(graphFullContainer.value) : null;
      if (fullChart) {
        updateFullGraphData(fullChart, graphData.value.nodes, graphData.value.links);
      } else {
        // 如果独立视图图表未初始化，尝试初始化
        nextTick(() => {
          initGraphFull();
        });
      }
    }

  } catch (err) {
    console.error("图谱查询失败:", err);
    graphError.value = "图谱数据查询失败: " + err.message;
    // 即使出错也尝试更新图表为空状态
    if (currentView.value === 'graph' && graphFullContainer.value) {
      const fullChart = echarts.getInstanceByDom(graphFullContainer.value);
      if (fullChart) {
        updateFullGraphData(fullChart, [], []);
      }
    }
  } finally {
    graphLoading.value = false;
  }
};

// 模拟进度更新
// 进度模拟
// 取消请求
// 取消请求
// 添加重置图谱的函数
// 重置图谱
// 获取知识点和试题
// home 搜索
const checkHealth = async () => {
  try {
    const response = await fetch(`${API_BASE_URL}/health`);
    const data = await response.json();
    console.log('API健康状态:', data);
  } catch (err) {
    console.error('API健康检查失败:', err);
  }
};

// 窄屏图谱：节点更密、标签更短、边文字隐藏，避免画布被拉散后文字出屏
const graphOptionsForViewport = () => {
  if (typeof window === 'undefined' || window.innerWidth >= 768) return graphOptions;
  return {
    ...graphOptions,
    series: [{
      ...graphOptions.series[0],
      zoom: 0.8,
      force: { repulsion: 700, edgeLength: [50, 130], gravity: 0.08, layoutAnimation: true, friction: 0.6 },
      label: { ...graphOptions.series[0].label, fontSize: 10, position: 'top', padding: [2, 3] },
      lineStyle: { ...graphOptions.series[0].lineStyle, width: 1, opacity: 0.55 }
    }]
  };
};

// 初始化独立视图的图表
const initGraphFull = () => {
  if (!graphFullContainer.value) {
    console.error("独立图谱容器未找到");
    console.log("DOM元素状态:", document.getElementById("neovis-graph-full"));
    return;
  }

  try {
    console.log("开始初始化独立图表...");
    
    // 确保容器有尺寸
    graphFullContainer.value.style.width = '100%';
    graphFullContainer.value.style.height = '100%';
    
    // 清除可能存在的旧实例
    const existingChart = echarts.getInstanceByDom(graphFullContainer.value);
    if (existingChart) {
      existingChart.dispose();
    }
    
    const fullChart = echarts.init(graphFullContainer.value);
    console.log("独立视图ECharts实例创建成功");
    
    // 设置初始空数据
    const baseOpts = graphOptionsForViewport();
    fullChart.setOption({
      ...baseOpts,
      series: [{
        ...baseOpts.series[0],
        data: [],
        links: []
      }]
    });
    
    // 自适应大小：横竖屏切换时重排图谱
    window.addEventListener('resize', () => {
      const chart = echarts.getInstanceByDom(graphFullContainer.value);
      chart?.resize();
      if (chart && graphData.value) {
        updateFullGraphData(chart, graphData.value.nodes, graphData.value.links);
      }
    });
    
    // 如果已有数据，加载到新图表
    if (graphData.value) {
      updateFullGraphData(fullChart, graphData.value.nodes, graphData.value.links);
    }
    
    console.log("独立图表初始化成功");
  } catch (err) {
    console.error("独立图表初始化失败:", err);
    graphError.value = "独立图表初始化失败: " + err.message;
  }
};

// 更新独立视图的图表数据
const updateFullGraphData = (chart, nodes, links) => {
  if (!chart) {
    console.error("独立图表实例未找到");
    return;
  }

  console.log("开始更新独立图表数据:", { nodes, links });

  // 确保数据格式正确
  const validNodes = Array.isArray(nodes) ? nodes : [];
  const validLinks = Array.isArray(links) ? links : [];

  console.log("有效数据:", { validNodes, validLinks });

  const baseOpts = graphOptionsForViewport();
  const nodeScale = window.innerWidth < 768 ? 0.7 : 1;
  const option = {
    ...baseOpts,
    series: [{
      ...baseOpts.series[0],
      data: validNodes.map(node => ({
        ...node,
        itemStyle: {
          color: node.color || '#1976d2',
          opacity: node.isBaseNode ? 1 : 0.8,
          borderWidth: node.isBaseNode ? 3 : 2
        },
        symbolSize: (node.isBaseNode ? 65 : (node.symbolSize || 50)) * nodeScale,
        label: {
          ...baseOpts.series[0].label,
          show: true
        }
      })),
      links: validLinks.map(link => ({
        ...link,
        lineStyle: {
          ...baseOpts.series[0].lineStyle,
          curveness: Math.random() * 0.3
        },
        label: {
          show: window.innerWidth >= 768,
          formatter: link.label,
          fontSize: 10,
          color: '#64748b',
          position: 'middle'
        }
      }))
    }]
  };

  // 如果没有数据，显示提示信息
  if (validNodes.length === 0) {
    option.graphic = [{
      type: 'text',
      left: 'center',
      top: 'middle',
      style: {
        text: '暂无相关图谱数据',
        fontSize: 14,
        fill: '#64748b'
      }
    }];
  } else {
    option.graphic = [];
  }

  console.log("设置独立图表选项:", option);
  chart.setOption(option, true);

  // 如果有数据，调整布局
  if (validNodes.length > 0) {
    setTimeout(() => {
      chart?.setOption({
        series: [{
          force: {
            layoutAnimation: true,
            repulsion: window.innerWidth < 768
              ? (validNodes.length < 5 ? 200 : 600)
              : (validNodes.length < 5 ? 300 : 1500),
            edgeLength: window.innerWidth < 768
              ? [40, 110]
              : (validNodes.length < 5 ? [50, 150] : [50, 200])
          },
          nodeScaleRatio: validNodes.length < 5 ? 0.8 : 0.7
        }]
      });
    }, 10);
  }
};

// 监听图谱数据变化，同步更新独立视图
watch(graphData, (newData) => {
  if (currentView.value === 'graph' && graphFullContainer.value) {
    nextTick(() => {
      const fullChart = echarts.getInstanceByDom(graphFullContainer.value);
      if (fullChart && newData) {
        updateFullGraphData(fullChart, newData.nodes, newData.links);
      }
    });
  }
});

// 知识图谱独立探索（不依赖出题搜索）
const clearGraph = () => {
  graphData.value = null;
  graphKeyword.value = '';
  const fullChart = graphFullContainer.value ? echarts.getInstanceByDom(graphFullContainer.value) : null;
  if (fullChart) {
    fullChart.setOption({ series: [{ data: [], links: [] }], graphic: [] });
  }
};

const exploreGraph = () => {
  const kw = graphKeyword.value.trim();
  if (!kw) return;
  searchGraphByKeyword(kw);
};

// 组件挂载时检查API健康状态
onMounted(() => {
  checkHealth();
  fetchMe();
});

// 用户区（侧栏左下角）：头像 + 名字/角色；P3：avatar_url 真头像 + 账户设置（改密/头像）
const userMenuOpen = ref(false)
const showAccount = ref(false)
const avatarKey = ref(0)  // 头像上传后强制刷新缓存
const viewTitle = computed(() => ({ qa: '医学问答', graph: '知识图谱', library: '指南知识库', admin: '系统管理' }[currentView.value] || 'Med Q&A'))
const avatarSrc = computed(() => {
  const u = user.value
  if (!u || !u.avatar_url) return ''
  return u.avatar_url + (u.avatar_url.includes('?') ? '&' : '?') + 'v=' + avatarKey.value
})
const avatarChar = computed(() => {
  const n = (user.value?.username || '?').trim()
  return n ? n[0].toUpperCase() : '?'
})
const avatarColor = computed(() => {
  const palette = ['#2e6edf', '#7c3aed', '#0891b2', '#059669', '#d97706', '#dc2626', '#db2777', '#4f46e5']
  const n = user.value?.username || ''
  let h = 0
  for (let i = 0; i < n.length; i++) h = (h * 31 + n.charCodeAt(i)) >>> 0
  return palette[h % palette.length]
})

const openAccount = () => {
  userMenuOpen.value = false
  showAccount.value = true
}
const onAccountUpdated = async () => {
  await fetchMe()
  avatarKey.value++
}
const onLogout = async () => {
  userMenuOpen.value = false
  await logout()
};

// 监听视图变化，确保在视图DOM更新后图表能正确初始化
watch(currentView, (newView) => {
  if (newView === 'graph') nextTick(() => initGraphFull());
});

// setTimeout 已移除
</script>

<template>
  <LoginView v-if="authChecked && !user && !isAnonymous" />
  <div v-else-if="user || isAnonymous" class="app-container">
    <div class="app-header">
      <button class="mobile-menu-btn" @click="sidebarOpen = !sidebarOpen" aria-label="菜单">
        <svg xmlns="http://www.w3.org/2000/svg" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="3" y1="6" x2="21" y2="6"/><line x1="3" y1="12" x2="21" y2="12"/><line x1="3" y1="18" x2="21" y2="18"/></svg>
      </button>
      <div class="logo">{{ viewTitle }}</div>
    </div>
    
    <div class="main-content" :class="{ 'with-collapsed': sidebarCollapsed, 'is-scroll': currentView !== 'qa' }">
      <QAPage v-if="currentView === 'qa'" />
      <GuidelineLibrary v-if="currentView === 'library'" />
      <SettingsView v-if="currentView === 'admin'" />
      <!-- QAChat 已移除（QAPage 取代） -->
      <!-- 左侧导航栏 -->
      <div class="left-navigation" :class="{ 'sidebar-open': sidebarOpen, 'sidebar-collapsed': sidebarCollapsed }">
        <div class="nav-logo">
          <div class="logo-brand">
            <BrandLogo :size="28" glow />
            <span class="logo-text" v-show="!sidebarCollapsed">Med Q&A</span>
          </div>
          <span class="collapse-btn" @click="sidebarCollapsed = !sidebarCollapsed; sidebarOpen = false" :title="sidebarCollapsed ? '展开侧栏' : '收起侧栏'">{{ sidebarCollapsed ? '»' : '«' }}</span>
        </div>
        
        <ul class="nav-menu">
          <li class="nav-item" :class="{ active: currentView === 'qa' }">
            <a href="#" class="nav-link" @click.prevent="switchView('qa')">
              <span class="nav-icon">
                <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/><line x1="11" y1="8" x2="11" y2="12"/><line x1="11" y1="16" x2="11.01" y2="16"/></svg>
              </span>
              <span class="nav-text">医学问答</span>
            </a>
          </li>

          <!-- 主页已移除（出题功能剔除） -->
          
          <li v-if="!isAnonymous" class="nav-item" :class="{ 
            active: currentView === 'graph',
          }">
            <a href="#" class="nav-link" @click.prevent="switchView('graph')">
              <span class="nav-icon">
                <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                  <polyline points="22 12 18 12 15 21 9 3 6 12 2 12"></polyline>
                </svg>
              </span>
              <span class="nav-text">知识图谱</span>
            </a>
          </li>
          
          <li v-if="!isAnonymous" class="nav-item" :class="{ active: currentView === 'library' }">
            <a href="#" class="nav-link" @click.prevent="switchView('library')">
              <span class="nav-icon">
                <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/><line x1="9" y1="7" x2="16" y2="7"/><line x1="9" y1="11" x2="16" y2="11"/></svg>
              </span>
              <span class="nav-text">指南知识库</span>
            </a>
          </li>

          <!-- 知识点菜单已移除（功能被 QA 依据列表替代） -->

          <li v-if="isAdmin" class="nav-item" :class="{ active: currentView === 'admin' }">
            <a href="#" class="nav-link" @click.prevent="switchView('admin')">
              <span class="nav-icon">
                <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>
              </span>
              <span class="nav-text">系统管理</span>
            </a>
          </li>
        </ul>

        <!-- 用户区（侧栏左下角）；匿名态显示登录入口 -->
        <div v-if="isAnonymous && !user" class="nav-user">
          <button class="nav-user-btn" @click="isAnonymous = false" title="登录">
            <span class="user-avatar" style="background:#2e6edf">🔐</span>
            <span class="nav-user-meta">
              <span class="nav-user-name">访客模式</span>
              <span class="nav-user-role">点击登录</span>
            </span>
          </button>
        </div>
        <div v-else class="nav-user" :class="{ 'user-menu-open': userMenuOpen }">
          <div v-if="userMenuOpen" class="nav-user-overlay" @click="userMenuOpen = false"></div>
          <button class="nav-user-btn" @click="userMenuOpen = !userMenuOpen" :title="user.username">
            <span class="user-avatar" :style="{ background: avatarColor }">
              <img v-if="avatarSrc" :src="avatarSrc" alt="" />
              <template v-else>{{ avatarChar }}</template>
            </span>
            <span class="nav-user-meta">
              <span class="nav-user-name">{{ user.username }}</span>
              <span class="nav-user-role">{{ user.role === 'admin' ? '管理员' : '用户' }}</span>
            </span>
          </button>
          <div v-if="userMenuOpen" class="nav-user-menu">
            <button class="nav-user-menu-item" @click="openAccount">账户设置</button>
            <button v-if="isAdmin" class="nav-user-menu-item" @click="userMenuOpen = false; switchView('admin')">系统管理</button>
            <button class="nav-user-menu-item" @click="onLogout">退出登录</button>
          </div>
        </div>
      </div>
      
      <!-- 主页内容 -->
      <div v-if="sidebarOpen" class="sidebar-overlay" @click="sidebarOpen = false"></div>

      <!-- home 视图已移除 -->
      
      <!-- 知识图谱独立视图 -->
      <div v-if="currentView === 'graph'" class="graph-view-container">
        <!-- 页头：与其他页面统一放在内容区左上角 -->
        <div class="graph-head mg-page-head">
          <h2 class="mg-page-title">知识图谱</h2>
          <div v-if="graphData" class="graph-info">关键词: {{ graphData.query }}</div>
        </div>
        <!-- 独立搜索框（解耦出题链路） -->
        <div class="graph-search-bar">
          <input
            v-model="graphKeyword"
            class="mg-input"
            placeholder="输入关键词探索知识图谱，如：糖尿病、高血压…"
            name="graph-keyword"
            @keyup.enter="exploreGraph"
          />
          <button class="mg-btn mg-btn--primary" :disabled="!graphKeyword.trim() || graphLoading" @click="exploreGraph">
            {{ graphLoading ? '探索中…' : '探索' }}
          </button>
          <button v-if="graphData && graphData.nodes && graphData.nodes.length > 0" class="mg-btn mg-btn--quiet clear-btn" @click="clearGraph">清空</button>
        </div>
        <!-- 图谱区域：浅灰底上的白色内容块，不再整页白板 -->
        <div class="graph-section graph-full">
          <div class="card-content graph-content custom-scrollbar">
            <div v-if="graphLoading" class="skeleton-container skeleton-graph">
              <div class="skeleton-circle"></div>
              <div class="skeleton-lines">
                <div class="skeleton-line"></div>
                <div class="skeleton-line"></div>
                <div class="skeleton-line"></div>
              </div>
            </div>
            <div v-if="graphError" class="graph-error-message">
              <svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <circle cx="12" cy="12" r="10"></circle>
                <line x1="12" y1="8" x2="12" y2="12"></line>
                <line x1="12" y1="16" x2="12.01" y2="16"></line>
              </svg>
              {{ graphError }}
            </div>
            <div id="neovis-graph-full" ref="graphFullContainer" class="graph-container graph-container-full"></div>
            <div v-if="!graphData || !graphData.nodes || graphData.nodes.length === 0" class="graph-placeholder">
              <svg xmlns="http://www.w3.org/2000/svg" width="36" height="36" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1" stroke-linecap="round" stroke-linejoin="round">
                <circle cx="12" cy="12" r="10"></circle>
                <line x1="8" y1="12" x2="16" y2="12"></line>
              </svg>
              <div>搜索关键词查看知识图谱</div>
            </div>
          </div>
        </div>
      </div>
      
      <!-- 知识点独立视图已移除 -->
    </div>
  </div>
  <div v-else class="auth-checking">正在检查登录状态…</div>
  <!-- P3 账户设置（改密/头像）；must_change_password 时强制弹出不可关 -->
  <AccountDialog
    v-if="user && (showAccount || user.must_change_password)"
    :forced="!!user.must_change_password"
    @close="showAccount = false"
    @updated="onAccountUpdated"
  />
</template>

<style>
/* 导入字体 */
@import url('https://fonts.googleapis.com/css2?family=Noto+Sans+SC:wght@300;400;500;700&display=swap');

/* 重置默认样式 */
* {
  margin: 0;
  padding: 0;
  box-sizing: border-box;
}

html, body {
  height: 100%;
  width: 100%;
  overflow: hidden;
  font-family: 'Noto Sans SC', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Oxygen, Ubuntu, sans-serif;
  color: var(--mg-text);
  background-color: var(--mg-bg);
}

#app {
  height: 100%;
  width: 100%;
}

.app-container {
  height: 100%;
  width: 100%;
  background: var(--mg-bg);
}

/* 桌面端：侧栏已有品牌区，不再重复一条空白蓝顶栏；移动端才显示 */
.app-header {
  display: none;
  background: var(--mg-primary);
  color: #fff;
  min-height: var(--mg-header-h);
  padding: 0 16px 0 56px;
  box-shadow: 0 2px 10px rgba(15, 23, 42, 0.12);
  z-index: 10;
  position: relative;
}

.logo {
  font-size: 17px;
  font-weight: 600;
  letter-spacing: 0.3px;
}

.main-content {
  flex: 1;
  padding: 25px;
  display: flex;
  flex-direction: column;
  max-width: 80%;
  margin: 0 auto;
  width: 100%;
  min-height: 0;
  overflow: hidden;
  gap: 20px;
}

/* 搜索+进度样式 已移除 */
/* 骨架屏 */
.skeleton-container {
  display: flex;
  flex-direction: column;
  gap: 15px;
}

.skeleton-graph {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  height: 100%;
}

.skeleton-circle {
  width: 100px;
  height: 100px;
  border-radius: 50%;
  background: linear-gradient(90deg, #f1f5f9 0%, #e2e8f0 50%, #f1f5f9 100%);
  background-size: 200% 100%;
  animation: shimmer 1.5s infinite;
  margin-bottom: 20px;
}

.skeleton-lines {
  width: 80%;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.skeleton-line {
  height: 10px;
  background: linear-gradient(90deg, #f1f5f9 0%, #e2e8f0 50%, #f1f5f9 100%);
  background-size: 200% 100%;
  animation: shimmer 1.5s infinite;
  border-radius: 4px;
}

@keyframes shimmer {
  0% {
    background-position: 200% 0;
  }
  100% {
    background-position: -200% 0;
  }
}

/* 淡入动画 已移除 */
/* content-section 布局 已移除 */
.card {
  background-color: var(--mg-surface);
  border: 1px solid var(--mg-border);
  border-radius: var(--mg-radius);
  box-shadow: var(--mg-shadow);
  display: flex;
  flex-direction: column;
  overflow: hidden;
  transition: all 0.3s ease;
  width: 100%;
  box-sizing: border-box;
}

.card:hover {
  box-shadow: 0 12px 32px rgba(0, 0, 0, 0.08);
  transform: translateY(-2px);
}

.card-header {
  padding: 15px 20px;
  font-size: 18px;
  font-weight: 600;
  color: #1e40af;
  border-bottom: 1px solid #e5e7eb;
  display: flex;
  justify-content: space-between;
  align-items: center;
  background: linear-gradient(to right, #f8faff, #f0f7ff);
}

.card-title {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0;
}

.related-keywords {
  font-size: 12px;
  color: #64748b;
  font-weight: normal;
  background-color: #f1f5f9;
  padding: 3px 8px;
  border-radius: 4px;
  margin-right: 20px;
}

.card-content {
  flex: 1;
  padding: 25px;
  overflow: auto;
  position: relative;
  min-height: 120px;
}

.custom-scrollbar {
  scrollbar-width: thin;
  scrollbar-color: #cbd5e1 transparent;
}

.custom-scrollbar::-webkit-scrollbar {
  width: 8px;
}

.custom-scrollbar::-webkit-scrollbar-track {
  background: transparent;
}

.custom-scrollbar::-webkit-scrollbar-thumb {
  background-color: #cbd5e1;
  border-radius: 4px;
}

.custom-scrollbar::-webkit-scrollbar-thumb:hover {
  background-color: #94a3b8;
}

/* knowledge 卡片 已移除 */
/* quiz+试题样式 已移除 */
/* 加载动画 已移除 */
/* 响应式布局优化 */
@media screen and (max-width: 768px) {
  .main-content {
    padding: 15px;
  }

  .content-section {
    flex-direction: column;
    gap: 15px;
  }

  .left-section {
    flex: none;
    height: auto;
  }

  .quiz-section {
    flex: none;
    height: auto;
    max-width: none;
  }

  .search-button {
    min-width: 90px;
    padding: 0 20px;
  }
}

.graph-container {
  width: 100%;
  height: 100%;
  background-color: #fff;
  border-radius: 8px;
  overflow: hidden;
  position: relative;
  min-height: 280px;
}

.graph-container-full {
  height: 100%;
  min-height: 280px;
}

.graph-content {
  position: relative;
  height: 100%;
  min-height: 0;
  padding: 0;
  overflow: hidden;
}

.graph-error-message {
  position: absolute;
  top: 50%;
  left: 50%;
  transform: translate(-50%, -50%);
  background-color: #fef2f2;
  color: #ef4444;
  padding: 12px 20px;
  border-radius: 6px;
  display: flex;
  align-items: center;
  gap: 8px;
  z-index: 10;
}

.graph-placeholder {
  position: absolute;
  top: 50%;
  left: 50%;
  transform: translate(-50%, -50%);
  text-align: center;
  color: #94a3b8;
  z-index: 5;
}

.graph-section {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background-color: var(--mg-surface);
  border: 1px solid var(--mg-border);
  border-radius: var(--mg-radius);
  box-shadow: var(--mg-shadow);
  overflow: hidden;
}
.graph-head { margin-bottom: 14px; flex-shrink: 0; }

.card-content {
  flex: 1;
  padding: 0;
  overflow: hidden;
  position: relative;
}

/* 添加左侧导航栏样式 */
.left-navigation {
  width: 260px;  /* 增加宽度 */
  height: 100vh;
  background-color: #fff;
  border-right: 1px solid #eaedf0;
  display: flex;
  flex-direction: column;
  position: fixed;
  top: 0;
  left: 0;
  z-index: 100;
  box-shadow: 0 0 10px rgba(0, 0, 0, 0.05);
}

.nav-logo {
  height: 70px;  /* 增加高度 */
  padding: 0 20px;  /* 增加内边距 */
  display: flex;
  align-items: center;
  justify-content: space-between;
  border-bottom: 1px solid #eaedf0;
}

.logo-brand {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}
.logo-brand :deep(.brand-logo-rod) { color: #1e40af; font-size: 26px; }
.logo-text {
  font-size: 19px;
  font-weight: 700;
  color: #1e40af;
  white-space: nowrap;
  animation: mg-logo-glow 4s ease-in-out infinite;
}
@keyframes mg-logo-glow {
  0%, 100% { text-shadow: 0 0 6px rgba(30,64,175,.16), 0 0 18px rgba(30,64,175,.08); }
  50%      { text-shadow: 0 0 14px rgba(30,64,175,.42), 0 0 32px rgba(46,110,223,.20), 0 0 54px rgba(46,110,223,.10); }
}
@media (prefers-reduced-motion: reduce) {
  .logo-text { animation: none; }
}

.collapse-btn {
  font-size: 18px;
  color: #8c9bab;
  cursor: pointer;
}

.nav-menu {
  flex: 1;
  list-style: none;
  padding: 20px 0;
  overflow-y: auto;
}

.nav-item {
  margin-bottom: 8px;
}

.nav-link {
  display: flex;
  align-items: center;
  padding: 12px 20px;  /* 增加内边距 */
  color: #5a6877;
  text-decoration: none;
  transition: all 0.3s;
}

.nav-link:hover {
  background-color: #f5f7f9;
}

.nav-item.active .nav-link {
  color: #2e6edf;
  background-color: #e6f0ff;
  font-weight: 500;
}

.nav-icon {
  margin-right: 12px;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #8c9bab;
}

.nav-item.active .nav-icon {
  color: #2e6edf;
}

.nav-text {
  font-size: 15px;  /* 增加字体大小 */
}

.nav-footer {
  padding: 20px 0;
  border-top: 1px solid #eaedf0;
}

/* 调整主内容区域以适应导航栏 */
.main-content {
  margin-left: var(--mg-sidebar-w);
  width: calc(100% - var(--mg-sidebar-w));
  padding: 20px 24px 24px;
  height: 100vh;
  min-height: 0;
  max-width: 100%;
}
.main-content.is-scroll { overflow-y: auto; -webkit-overflow-scrolling: touch; }

/* 响应式调整 */
@media screen and (max-width: 992px) {
  .left-navigation {
    width: 60px;
  }
  
  .main-content {
    margin-left: 60px;
    width: calc(100% - 60px);
  }
}

/* 所有页面统一内容区内边距：标题与卡片左边缘保持同一条线 */

/* 关键词：灰小字（辅助信息，非标题），知识点/图谱两处统一 */
.related-keywords, .graph-info {
  font-size: 12px;
  font-weight: 400;
  color: #8c9bab;
  text-align: right;
  line-height: 1.6;
  max-width: 62%;
}

.app-header {
  box-sizing: border-box;
  align-items: center;
}

/* ===== 桌面端：侧边栏折叠（「«」按钮） ===== */
@media screen and (min-width: 993px) {
  .left-navigation.sidebar-collapsed {
    width: 60px;
    transition: width 0.3s cubic-bezier(0.4, 0, 0.2, 1);
  }
  .left-navigation.sidebar-collapsed .nav-text,
  .left-navigation.sidebar-collapsed .logo-text {
    display: none;
  }
  .left-navigation.sidebar-collapsed .nav-link {
    justify-content: center;
    padding: 12px 0;
  }
  .left-navigation.sidebar-collapsed .nav-icon {
    margin-right: 0;
  }
  .left-navigation.sidebar-collapsed .nav-logo {
    justify-content: center;
    padding: 0 8px;
    height: 56px;
  }
  .main-content.with-collapsed {
    margin-left: 60px;
    width: calc(100% - 60px);
    transition: margin-left 0.3s cubic-bezier(0.4, 0, 0.2, 1);
  }
  /* 折叠态：用户区只留头像，菜单悬出 */
  .left-navigation.sidebar-collapsed .nav-user {
    padding: 12px 0;
  }
  .left-navigation.sidebar-collapsed .nav-user-btn {
    justify-content: center;
    padding: 8px 0;
  }
  .left-navigation.sidebar-collapsed .nav-user-meta {
    display: none;
  }
  .left-navigation.sidebar-collapsed .nav-user-menu {
    left: 70px;
    right: auto;
    width: 160px;
    bottom: 12px;
  }
}

/* ===== 移动端：汉堡抽屉（第三轮） ===== */
.mobile-menu-btn {
  display: none;
  background: none;
  border: none;
  color: white;
  cursor: pointer;
  padding: 8px;
  margin-right: 12px;
  border-radius: 8px;
  flex-shrink: 0;
}
.sidebar-overlay {
  display: none;
}
@media screen and (max-width: 992px) {
  .mobile-menu-btn {
    display: flex;
    align-items: center;
    justify-content: center;
    position: absolute;
    left: 12px;
    top: 50%;
    transform: translateY(-50%);
  }
  .app-header {
    display: flex;
    position: relative;
    align-items: center;
    height: var(--mg-header-h);
    padding: 0 16px 0 56px;
  }
  .left-navigation {
    width: 240px;
    transform: translateX(-100%);
    transition: transform 0.3s cubic-bezier(0.4, 0, 0.2, 1);
    box-shadow: 4px 0 24px rgba(0,0,0,0.15);
    z-index: 1001;
  }
  .left-navigation.sidebar-open {
    transform: translateX(0);
  }
  .sidebar-open .nav-text { display: inline; }
  .sidebar-open .logo-text { display: block; }
  .sidebar-open .nav-link {
    justify-content: flex-start;
    padding: 12px 20px;
  }
  .sidebar-open .nav-icon { margin-right: 12px; }
  .sidebar-open .nav-logo {
    justify-content: space-between;
    padding: 0 20px;
    height: 70px;
  }
  .sidebar-overlay {
    display: block;
    position: fixed;
    inset: 0;
    background: rgba(0, 0, 0, 0.35);
    z-index: 1000;
    backdrop-filter: blur(2px);
  }
  .main-content {
    margin-left: 0;
    width: 100%;
    height: calc(100dvh - var(--mg-header-h));
    padding: 12px;
  }
}

/* ===== 移动端优化（第二轮：搜索框/排序/间距） ===== */
@media screen and (max-width: 576px) {
  /* 搜索框：按钮缩窄 + 间距收紧，不再溢出 */
  .search-wrapper { padding: 0 6px 0 12px; }
  .search-input { min-width: 0; font-size: 14px; padding: 8px 10px; }
  .search-button { padding: 8px 12px; font-size: 13px; min-width: 48px; flex-shrink: 0; }
  .search-section { margin: 10px 0; padding: 10px; }

  /* 内容排序：试题 → 图谱 → 知识点（结果先行） */
  .home-full .knowledge-view-container { order: 3; }
  .home-full .graph-view-container { order: 2; }

  /* 间距收紧 */
  .main-content { gap: 10px; padding: 10px; }
}

/* ===== 移动端适配（改造QA附带优化，纯新增） ===== */
@media screen and (max-width: 992px) {
  .nav-text, .logo-text { display: none; }
  .nav-link { justify-content: center; padding: 12px 0; }
  .nav-icon { margin-right: 0; }
  .nav-logo { justify-content: center; padding: 0 8px; height: 56px; }
  .app-header { padding: 0 16px 0 56px; }
  .main-content { padding: 12px; gap: 12px; }
  .search-section { margin: 16px 0; padding: 14px; }
}
@media screen and (max-width: 576px) {
  .logo { font-size: 18px; }
  .search-section { margin: 12px 0; padding: 12px; }
  .main-content { padding: 12px; }
}

/* 添加导航项禁用状态 */
.nav-item.disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.nav-item.disabled .nav-link {
  pointer-events: none;
}

.nav-item.disabled .nav-link:hover {
  background-color: transparent;
}

/* 知识图谱独立搜索框（控件样式来自全站 theme.css） */
.graph-search-bar { display: flex; gap: 10px; margin-bottom: 14px; flex-shrink: 0; }
.graph-search-bar input { flex: 1; }

/* 知识图谱独立视图样式 */
.graph-view-container {
  width: 100%;
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.graph-full { flex: 1; min-height: 0; }

@media (max-width: 768px) {
  .graph-search-bar { gap: 8px; }
  .graph-search-bar input { flex: 1 1 100%; }
  .graph-search-bar button { flex: 1; }
  .graph-view-container .card-header { padding: 12px 14px; }
  .graph-view-container .card-title { padding: 0; font-size: 15px; }
  .graph-info { max-width: 50%; font-size: 11px; }
}

/* 知识点视图+主页+搜索Logo 已移除 */

/* P1 登录态：用户区在侧栏左下角（参考 WorkBuddy/MiMo） */
.nav-user { position: relative; border-top: 1px solid #eaedf0; padding: 12px 14px; }
.nav-user-btn {
  display: flex; align-items: center; gap: 10px; width: 100%;
  padding: 8px 10px; border: none; border-radius: 10px;
  background: transparent; cursor: pointer; text-align: left;
  transition: background 0.2s;
}
.nav-user-btn:hover, .user-menu-open .nav-user-btn { background: #f0f4f9; }
.user-avatar {
  width: 36px; height: 36px; border-radius: 50%; flex-shrink: 0;
  display: flex; align-items: center; justify-content: center;
  color: #fff; font-size: 15px; font-weight: 600; overflow: hidden;
  user-select: none;
}
.user-avatar img { width: 100%; height: 100%; object-fit: cover; }
.nav-user-meta { display: flex; flex-direction: column; min-width: 0; }
.nav-user-name { font-size: 13px; font-weight: 600; color: #334155; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.nav-user-role { font-size: 11px; color: #8c9bab; margin-top: 1px; }
.nav-user-menu {
  position: absolute; bottom: calc(100% + 6px); left: 14px; right: 14px;
  background: #fff; border: 1px solid #e2e8f0; border-radius: 10px;
  box-shadow: 0 10px 28px rgba(0, 0, 0, 0.12); padding: 6px; z-index: 200;
}
.nav-user-overlay { position: fixed; inset: 0; z-index: 199; background: transparent; }
.nav-user-menu-item {
  display: block; width: 100%; padding: 9px 12px; border: none; border-radius: 7px;
  background: transparent; color: #475569; font-size: 13px; text-align: left; cursor: pointer;
}
.nav-user-menu-item:hover { background: #f1f5f9; color: #dc2626; }
.auth-checking { min-height: 100vh; display: flex; align-items: center; justify-content: center; color: #64748b; font-size: 13px; }
</style>
