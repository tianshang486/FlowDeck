import js from '@eslint/js'
import pluginVue from 'eslint-plugin-vue'
import { withVueTs, vueTsConfigs } from '@vue/eslint-config-typescript'

// FlowDeck 前端 ESLint flat config
// 原则：只启用错误预防类规则（真问题），不启用任何风格类规则
// - @eslint/js recommended：JS 基础错误
// - eslint-plugin-vue flat/essential：Vue3 错误预防（essential 级别，无风格类）
// - vueTsConfigs.recommended：typescript-eslint recommended（非 type-aware）
export default withVueTs(
  {
    ignores: [
      'dist/**',
      'node_modules/**',
    ],
  },
  js.configs.recommended,
  pluginVue.configs['flat/essential'],
  vueTsConfigs.recommended,
  {
    rules: {
      // 项目既定命名约定包含单词条组件（Btn/Card/Empty/Modal/Spinner 等），不改文件名
      'vue/multi-word-component-names': 'off',
      // uitasks 表单组件族的既定设计：父组件把 reactive 对象作为可变模型传入
      // （TaskMetaForm.meta / ApiTaskForm.request 等），子组件直接改字段而非逐字段
      // emit——复杂表单（HTTP 任务几十个字段）走 update 事件是纯样板。该规则无法
      // 区分「字段级突变（本族有意为之）」与「整体替换 prop（真正危险）」，属于误报
      'vue/no-mutating-props': 'off',
      // 风格类：类型断言语法偏好（as const vs 字面量），不涉及运行时错误
      '@typescript-eslint/prefer-as-const': 'off',
      // 风格类：命名空间声明语法偏好
      '@typescript-eslint/prefer-namespace-keyword': 'off',
    },
  },
)
