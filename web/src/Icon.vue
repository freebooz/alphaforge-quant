<script setup lang="ts">
defineProps<{ name:string }>();
const paths:Record<string,string>={
collapse:'M12 6l-6 6 6 6m6-12-6 6 6 6',
bars:'M4 3v17h17M9 15V9m5 6V4m5 11v-4',
trend:'M2 18l7-7 4 4 9-10m-7 0h7v7',
bolt:'M13.5 2 4 14h7l-.5 8L20 10h-7l.5-8Z',
drive:'M2 14l3-9h14l3 9v4q0 2-2 2H4q-2 0-2-2zM2 14h20M6 17h.1M10 17h.1',
box:'m12 2 9 5v10l-9 5-9-5V7zM3 7l9 5 9-5m-9 5v10m-4.5-17.5 9 5',
triangle:'M10.3 4a2 2 0 0 1 3.4 0L22 18a2 2 0 0 1-1.7 3H3.7A2 2 0 0 1 2 18L10.3 4ZM12 9v5m0 3v.1',
settings:'M4 6h7m4 0h5M4 12h2m4 0h10M4 18h10m4 0h2M11 4h4v4h-4zM6 10h4v4H6zM14 16h4v4h-4z',
 clock:'M12 2a10 10 0 1 0 0 20 10 10 0 1 0 0-20M12 6v6l4 3',
 left:'M15 5l-7 7 7 7',lock:'M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3m-4 4v3',
 target:'M12 2a10 10 0 1 0 0 20 10 10 0 1 0 0-20m0 5a5 5 0 1 0 0 10 5 5 0 1 0 0-10m0 5 9-9',
 cpu:'M5 5h14v14H5zM9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3',
 calendar:'M3 5h18v16H3zM3 10h18M8 3v4m8-4v4M7 14h2m3 0h2M7 17h2',
grid:'M4 3h5q1 0 1 1v5q0 1-1 1H4q-1 0-1-1V4q0-1 1-1zm10 0h6q1 0 1 1v5q0 1-1 1h-5q-1 0-1-1zM4 14h5q1 0 1 1v5q0 1-1 1H4q-1 0-1-1v-5q0-1 1-1zm11 0h5q1 0 1 1v5q0 1-1 1h-5q-1 0-1-1v-5q0-1 1-1z',
data:'M3 6a9 3.5 0 1 0 18 0A9 3.5 0 1 0 3 6v12a9 3.5 0 0 0 18 0V6M3 12a9 3.5 0 0 0 18 0',
flask:'M8 3h8M9 3v7L3.5 19Q3 21 5 21h14q2 0 1.5-2L15 10V3M7 14h10',
model:'M8 7a4 4 0 1 0 8 0 4 4 0 1 0-8 0zm-7 10a4 4 0 1 0 8 0 4 4 0 1 0-8 0zm14 0a4 4 0 1 0 8 0 4 4 0 1 0-8 0zM9 17h6M7 13l2-3m6 0 2 3',
chart:'M2 14l7-7 4 4 9-8m-5 0h5v5M4 17v4m5-9v9m5-6v6m5-10v10',
wallet:'M20 8V5q0-2-2-2H5a3 3 0 0 0 0 6h15q2 0 2 2v8q0 2-2 2H5q-3 0-3-3V6m20 7h-5a2 2 0 0 0 0 4h5',
shield:'M12 2Q6 5 3 5v7q0 6 9 10 9-4 9-10V5q-3 0-9-3ZM8 12l3 3 5-6',
file:'M5 2h10l5 5v15H4V2h1m9 0v6h6M8 12h8m-8 5h8',
panel:'M5 3h14q2 0 2 2v14q0 2-2 2H5q-2 0-2-2V5q0-2 2-2zm5 0v18',
right:'M9 5l7 7-7 7', arrow:'M3 12h18m-7-7 7 7-7 7', down:'m5 9 7 7 7-7',
expand:'M3 9V3h6m6 0h6v6m0 6v6h-6m-6 0H3v-6M3 3l6 6m6 6 6 6m0-18-6 6m-6 6-6 6',
logout:'M10 4H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h5m6-13 5 5-5 5M9 12h12',
display:'M4 4h16a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM12 17v4m-5 0h10',
layers:'M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5',
plus:'M12 3v18M3 12h18', close:'M5 5l14 14M5 19 19 5',
check:'M2 12a10 10 0 1 0 20 0 10 10 0 1 0-20 0m6 0 3 3 5-6',
warn:'M2 12a10 10 0 1 0 20 0 10 10 0 1 0-20 0m10-5v6m0 3v.5',
help:'M2 12a10 10 0 1 0 20 0 10 10 0 1 0-20 0m7-2a3 3 0 1 1 4 2.5q-1 .5-1 2m0 3v.1',
signal:'M2 12h5l3-8 4 16 3-8h5',downfile:'M12 2v13m-5-5 5 5 5-5M3 15v6h18v-6'
};
</script>
<template><svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path :d="paths[name]"/></svg></template>
