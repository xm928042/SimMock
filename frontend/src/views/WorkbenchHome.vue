<!-- 空态占位：用户在树上还没选接口时出现 -->
<template>
  <div class="placeholder">
    <el-icon :size="48" color="#c0c4cc"><DataLine /></el-icon>
    <p class="title">选择左侧接口开始编辑</p>
    <p class="hint">
      还没有接口？右键左侧目录可新建子目录或接口；空目录可以直接接入根节点。
    </p>
    <!-- REQ-062：新用户三步引导 -->
    <div class="guide">
      <div class="guide-title">一分钟建首个接口</div>
      <ol>
        <li>顶部点「新建接口」，填方法 + 路径（如 <code>GET /hello</code>）</li>
        <li>右侧编辑响应模板，如 <code>{"hello": "world"}</code>，点保存</li>
        <li>点模板工具条「试一试」→「测试发送」，看到 200 即成功</li>
      </ol>
      <p class="guide-note">访客（非成员）只能查看与试调用，建接口需联系负责人加入项目。</p>
    </div>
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
  padding: 24px;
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
/* REQ-062：三步引导卡 */
.guide {
  margin-top: 12px;
  max-width: 460px;
  background: #f8fafc;
  border: 1px solid #ebeef5;
  border-radius: 8px;
  padding: 12px 18px;
  font-size: 13px;
  text-align: left;
}
.guide-title {
  font-weight: 700;
  color: #303133;
  margin-bottom: 6px;
}
.guide ol {
  margin: 0;
  padding-left: 20px;
  display: grid;
  gap: 4px;
}
.guide code {
  font-family: ui-monospace, Menlo, Consolas, monospace;
  background: #eef2f7;
  padding: 0 4px;
  border-radius: 3px;
}
.guide-note {
  margin: 8px 0 0;
  font-size: 12px;
  color: #a8abb2;
}
</style>
