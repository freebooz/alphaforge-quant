<script setup lang="ts">
import { computed } from "vue";
type Candle = { day: string; bar: number[] | null; trades: number[] };
const props = defineProps<{ candles: Candle[]; symbol: string; interactive?:boolean; interval?:string }>();
const emit = defineEmits<{ select: [day:string] }>();
const plot = computed(() => {
  const data = props.candles,
    valid = data.flatMap((d) => (d.bar ? [d.bar] : []));
  if (!valid.length) return [];
  const min = Math.min(...valid.map((x) => x[2])),
    max = Math.max(...valid.map((x) => x[3]));
  const y = (v: number) => 22 + (134 * (max - v)) / Math.max(1, max - min);
  const volume = Math.max(1, ...valid.map((x) => x[4]));
  const width = Math.min(10, 630 / data.length);
  return data.flatMap(({ day, bar: b, trades }, i) =>
    b
      ? [
          {
            x: 16 + ((i + 0.5) * 760) / data.length,
            width,
            high: y(b[3]),
            low: y(b[2]),
            top: y(Math.max(b[0], b[1])),
            height: Math.max(1, Math.abs(y(b[0]) - y(b[1]))),
            volume: (40 * b[4]) / volume,
            color: b[1] >= b[0] ? "#5cdbc5" : "#fe868e",
            trade: trades[0],
            day,
            label:
              day +
              "　开 " +
              b[0] / 100 +
              "　高 " +
              b[3] / 100 +
              "　低 " +
              b[2] / 100 +
              "　收 " +
              b[1] / 100 +
              "　量 " +
              b[4],
          },
        ]
      : [],
  );
});
</script>
<template>
  <figure v-if="plot.length">
    <svg
      viewBox="0 0 792 220"
      role="img"
      :aria-label="symbol + ' 截至回放日的' + (interval || '日线') + '和成交量'"
    >
      <path d="M0 160H792 M0 216H792" stroke="#406294" />
      <g v-for="bar in plot" :key="bar.label" :fill="bar.color">
        <title>{{ bar.label }}</title>
        <path
          :d="'M' + bar.x + ' ' + bar.high + 'V' + bar.low"
          :stroke="bar.color"
        />
        <rect
          :x="bar.x - bar.width / 2"
          :y="bar.top"
          :width="bar.width"
          :height="bar.height"
        />
        <rect
          :x="bar.x - bar.width / 2"
          :y="216 - bar.volume"
          :width="bar.width"
          :height="bar.volume"
          opacity=".6"
        />
        <text
          v-if="bar.trade"
          :x="bar.x"
          :y="bar.high - 4"
          text-anchor="middle"
          fill="#f7cf6d"
          :role="interactive?'button':undefined"
          :tabindex="interactive?0:undefined"
          :aria-label="interactive?bar.day+' 成交详情':undefined"
          :style="{cursor:interactive?'pointer':'default'}"
          @click="emit('select',bar.day)"
          @keydown.enter="emit('select',bar.day)"
        >
          {{ bar.trade > 0 ? "买" : "卖" }}
        </text>
      </g>
    </svg>
    <figcaption>
      {{ symbol }}　{{ candles[0].day }} 至
      {{ candles.at(-1)?.day }}　{{ interval || '日线' }}与成交量，未记录的交易日留空。
    </figcaption>
  </figure>
</template>
<style scoped>
figure {
  max-width: 900px;
  margin: 10px auto;
}
svg {
  display: block;
  width: 100%;
}
figcaption {
  font-size: 12px;
}
</style>
