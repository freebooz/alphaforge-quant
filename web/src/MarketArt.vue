<template>
  <svg v-if="!code" class="atlas" viewBox="0 0 400 145" aria-hidden="true">
    <defs><pattern id="landDots" width="4" height="4" patternUnits="userSpaceOnUse"><circle cx="2" cy="2" r="1.2" fill="#1386ce"/></pattern></defs>
    <path fill="url(#landDots)" d="M2 39 28 24 77 14 100 20 134 12 148 18 124 32 110 33 123 45 98 58 84 75 72 76 89 92 73 85 48 68 39 45 26 36ZM120 8 165 2 145 20 130 26ZM88 89 106 84 135 101 123 118 107 143 98 117 86 104ZM165 56 183 40 198 23 208 32 230 23 276 12 324 19 372 17 399 29 366 39 349 57 332 49 308 74 291 80 300 97 283 89 273 74 254 96 245 74 224 69 227 83 208 65 194 55 181 60ZM178 62 202 64 216 83 232 83 218 100 204 131 189 128 187 101 164 94 159 78ZM320 111 346 98 366 119 352 135 340 126 315 130ZM385 130 395 123 387 141 380 142ZM310 94l17 6-22 2-13-6ZM343 57l-8 16-9 4Z"/>
  </svg>
  <svg v-else viewBox="0 0 240 100" class="city" fill="none" stroke="#56c6ff" stroke-width="1" aria-hidden="true">
    <defs>
      <pattern :id="'windows'+code" width="4" height="5" patternUnits="userSpaceOnUse"><path d="M0 0h4v5" stroke-width=".5"/></pattern>
    </defs>
    <path v-if="code==='HK'" d="M3 92 48 77 64 81 105 58 121 62 150 44 174 50 212 77 235 73" opacity=".5"/>
    <g opacity=".52" :fill="'url(#windows'+code+')'">
      <rect v-for="(h,i) in blocks[code]" :key="i" :x="6+i*13" :y="92-h" width="11" :height="h"/>
    </g>
    <g fill="#052142">
      <path v-if="code==='CN'" d="M80 92 92 70V46H96V70L108 92H102L94 78 86 92ZM94 46V5M91 47H97V71H91ZM91 37H97V47H91ZM89 30H99V36H89ZM133 92V60L139 54 145 60V92ZM158 92 154 35H172L169 92ZM157 38H169L166 47H160ZM188 92Q200 56 192 14L203 16Q214 65 208 92ZM194 24 204 26M195 32 205 34M195 42 207 44M195 53 208 55M194 65 209 67M192 76 209 78"/>
      <g v-if="code==='CN'"><circle cx="94" cy="46" r="6"/><circle cx="94" cy="70" r="8"/><path d="M86 70h16M88 46h12M94 54v8"/></g>
      <path v-else-if="code==='US'" d="M41 92V58H53V92M72 92V48H76V41H83V48H87V92M113 92 118 23H133L138 92ZM125 23V2M119 24 132 86 133 24 118 86ZM155 92V53H159L163 34 167 53H171V92M186 92V41H203V92M190 44V90M194 44V90M198 44V90"/>
      <path v-else d="M47 92V64L59 60V92M84 92V53L99 67V92ZM84 53V42M90 59V42M84 92 99 67M84 67 99 92M119 92V66H135V92M175 92 177 30Q183 4 190 30L193 92ZM181 23V92M186 23V92M177 36H190M176 51H191M176 66H192M211 92V57H222V92"/>
    </g>
    <path d="M2 92H239M36 95H227M121 98H202" opacity=".75"/>
  </svg>
</template>
<script setup lang="ts">
defineProps<{code?:string}>()
const blocks:Record<string,number[]>={
 CN:[4,6,10,12,8,17,12,9,20,28,18,13,24,13,26,17,12,6],
 US:[5,10,15,20,29,17,36,24,15,22,30,16,25,18,34,14,25,12],
 HK:[4,9,14,21,26,18,14,28,34,19,14,23,35,16,31,20,27,16]
}
</script>
