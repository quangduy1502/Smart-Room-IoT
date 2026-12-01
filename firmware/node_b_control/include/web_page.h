#pragma once
#include <pgmspace.h>

// Giao dien web nhung tren Node B (T07) - KHONG sua tay file nay.
// Nguon: firmware/node_b_control/web/index.html (Thanh vien B)
// Sinh lai bang: python gateway/tools/html_to_header.py
// API firmware can co: GET /api/status, POST /api/control {"state":true|false}
const char INDEX_HTML[] PROGMEM = R"rawliteral(
<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Node B - Điều khiển cục bộ</title>
<style>
body{font-family:system-ui,sans-serif;background:#0f172a;color:#f1f5f9;margin:0;padding:16px;display:flex;justify-content:center}
.card{background:#1e293b;border-radius:14px;padding:20px;max-width:420px;width:100%;box-shadow:0 8px 24px rgba(0,0,0,.35)}
h1{font-size:1.15rem;margin:0 0 4px;color:#38bdf8}
.conn{font-size:.8rem;color:#94a3b8;margin-bottom:14px;display:flex;align-items:center;gap:6px}
.dot{width:9px;height:9px;border-radius:50%;background:#ef4444}.dot.on{background:#22c55e}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:14px}
.m{background:#0f172a;padding:14px;border-radius:10px;text-align:center}
.l{font-size:.78rem;color:#94a3b8}.v{font-size:1.7rem;font-weight:700;margin-top:4px}
.st{display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;font-size:.9rem}
#stateText{font-weight:700}.son{color:#38bdf8}.soff{color:#94a3b8}
.btns{display:grid;grid-template-columns:1fr 1fr;gap:10px}
button{padding:14px;border:none;border-radius:10px;font-size:1rem;font-weight:600;cursor:pointer}
button:disabled{opacity:.45}
.on{background:#22c55e;color:#052e16}.off{background:#ef4444;color:#fff}
.meta{font-size:.75rem;color:#64748b;margin-top:12px;text-align:center}
#msg{min-height:1em;font-size:.8rem;margin-top:8px;text-align:center;color:#94a3b8}
</style>
</head>
<body>
<div class="card">
<h1>Smart Room - Node B (Local AP)</h1>
<div class="conn"><span class="dot" id="dot"></span><span id="connText">Đang kết nối...</span></div>
<div class="grid">
<div class="m"><div class="l">Nhiệt độ</div><div class="v" id="temp">--</div></div>
<div class="m"><div class="l">Độ ẩm</div><div class="v" id="humi">--</div></div>
</div>
<div class="st"><span>Làm mát (LED):</span><span id="stateText" class="soff">--</span></div>
<div class="btns">
<button class="on" id="bOn" onclick="setCooling(true)">BẬT</button>
<button class="off" id="bOff" onclick="setCooling(false)">TẮT</button>
</div>
<div id="msg"></div>
<div class="meta">ESP-NOW seq: <span id="seq">-</span> | cập nhật: <span id="age">-</span></div>
</div>
<script>
var busy=false,fails=0;
function $(i){return document.getElementById(i);}
function show(d){
var ok=d.sensor_valid&&d.seq>0;
$('temp').textContent=ok?d.temperature.toFixed(1)+' °C':'N/A';
$('humi').textContent=ok?d.humidity.toFixed(1)+' %':'N/A';
$('seq').textContent=d.seq;
var age=d.last_rx_ms>0?Math.round(d.last_rx_ms/1000):-1;
$('age').textContent=age<0?'chưa có':age+'s trước';
var stale=age<0||age>15;
$('dot').className='dot'+(stale?'':' on');
$('connText').textContent=stale?'Chưa nhận dữ liệu Node A (ESP-NOW)':'Đang nhận dữ liệu Node A';
var st=$('stateText');
st.textContent=d.cooling_state?'ĐANG BẬT':'ĐANG TẮT';
st.className=d.cooling_state?'son':'soff';
}
function poll(){
fetch('/api/status').then(function(r){return r.json();}).then(function(d){fails=0;show(d);})
.catch(function(){if(++fails>=2){$('dot').className='dot';$('connText').textContent='Mất kết nối tới Node B';}});
}
function setCooling(s){
if(busy)return;busy=true;$('bOn').disabled=$('bOff').disabled=true;$('msg').textContent='Đang gửi...';
fetch('/api/control',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({state:s})})
.then(function(r){return r.json();})
.then(function(d){$('msg').textContent=d.ok?'Đã '+(d.cooling_state?'bật':'tắt')+' LED':'Lỗi: '+(d.error||'?');poll();})
.catch(function(){$('msg').textContent='Không gửi được lệnh';})
.then(function(){busy=false;$('bOn').disabled=$('bOff').disabled=false;});
}
poll();setInterval(poll,2000);
</script>
</body>
</html>
)rawliteral";
