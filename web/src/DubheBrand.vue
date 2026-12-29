<template>
  <div class="dq-brand">
    <img src="./brand/dubhe-star.png" width="48" height="48" alt="" />
    <div>天枢量化<span>AlphaForge Quant</span></div>
  </div>
</template>

<style>
.dq-brand {
  display:flex; align-items:center; gap:.36em; flex:none; white-space:nowrap;
  color:var(--dq-white); font:700 var(--dq-brand-size)/1.25 var(--dq-font-sans);
  letter-spacing:.12em;
}
.dq-brand img {width:44px;height:44px}
.dq-brand span {
  display:block; font:600 var(--dq-caption)/1.25 "Segoe UI",sans-serif;
  color:var(--dq-ice); letter-spacing:.18em; margin-top:.32em;
}
</style>
