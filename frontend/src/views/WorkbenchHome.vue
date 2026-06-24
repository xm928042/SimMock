<!-- 空态占位：用户在树上还没选接口时出现 -->
<template>
  <div class="placeholder">
    <el-icon :size="48" color="#c0c4cc"><DataLine /></el-icon>
    <p class="title">选择左侧接口开始编辑</p>
    <p class="hint">
      还没有接口？右键左侧目录可新建子目录或接口；空目录可以直接接入根节点。
    </p>
  </div>
</template>

<script setup lang="ts">
import { DataLine } from '@element-plus/icons-vue'
</script>

<style scoped>
.placeholder {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  color: #909399;
}
.title {
  font-size: 16px;
  font-weight: 500;
  color: #606266;
  margin: 0;
}
.hint {
  font-size: 13px;
  margin: 0;
}
</style>
