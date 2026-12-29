<script setup lang="ts">
import { term } from "./display"
const network=defineModel<string>({required:true})
const options=[
  'auto','gru','lstm','rnn','cnn','mlp','attention_lstm','cnn_lstm','transformer','patch',''
]
</script>
<template>
  <label>时序候选
    <select v-model="network" aria-label="时序候选">
      <option v-for="key in options" :key="key" :value="key">{{key==='auto'?'V5 自动择优':key?term(key):'六周期兼容训练'}}</option>
    </select>
  </label>
</template>
