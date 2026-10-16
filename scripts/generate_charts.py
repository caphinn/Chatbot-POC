"""Generate visualization charts from daily_timeseries_stats.csv.

Outputs:
  1. PNG image: reports/charts/daily_safety_overview_52days.png
  2. Standalone Interactive HTML: reports/charts/interactive_dashboard_52days.html
"""
from __future__ import annotations

from pathlib import Path
import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import plotly.graph_objects as go
from plotly.subplots import make_subplots

ROOT = Path(__file__).resolve().parents[1]
CSV_PATH = ROOT / "data" / "generated" / "daily_timeseries_stats.csv"
OUT_DIR = ROOT / "reports" / "charts"
OUT_DIR.mkdir(parents=True, exist_ok=True)

df = pd.read_csv(CSV_PATH)
df['date_dt'] = pd.to_datetime(df['date'])

# -----------------------------------------------------------------------------
# 1. Matplotlib PNG (Static High-Res Graphic for Presentation / Report)
# -----------------------------------------------------------------------------
plt.rcParams['font.family'] = ['Tahoma', 'Leelawadee UI', 'DejaVu Sans']
plt.rcParams['axes.unicode_minus'] = False

fig, (ax1, ax2, ax3) = plt.subplots(3, 1, figsize=(16, 12), sharex=True)
fig.patch.set_facecolor('#ffffff')

# Subplot 1: Stacked Bar of Risk Levels + Dual Axis for Avg Risk Score
width = 0.75
p1 = ax1.bar(df['date_dt'], df['risk_low'], width, label='Low Risk (ต่ำ)', color='#2fb36d', alpha=0.85)
p2 = ax1.bar(df['date_dt'], df['risk_medium'], width, bottom=df['risk_low'], label='Medium Risk (กลาง)', color='#f5a524', alpha=0.85)
p3 = ax1.bar(df['date_dt'], df['risk_high'], width, bottom=df['risk_low'] + df['risk_medium'], label='High Risk (สูง)', color='#e5484d', alpha=0.85)

ax1.set_ylabel('จำนวนทริป (Trips)', fontsize=11, fontweight='bold', color='#1c2433')
ax1.set_title('1. สัดส่วนระดับความเสี่ยงของทริปรายวัน (Trip Risk Breakdown: Low / Medium / High)', fontsize=13, fontweight='bold', pad=10)
ax1.grid(axis='y', linestyle='--', alpha=0.4)
ax1.legend(loc='upper left', framealpha=0.9)

# Overlay Line for Average Risk Score on ax1
ax1_twin = ax1.twinx()
ax1_twin.plot(df['date_dt'], df['avg_risk_score'], color='#6366f1', linewidth=2.2, marker='o', markersize=3.5, label='Risk Score เฉลี่ย (0-100)')
ax1_twin.axhline(65, color='#e5484d', linestyle=':', linewidth=1.2, alpha=0.7, label='เกณฑ์ความเสี่ยงสูง (≥65)')
ax1_twin.axhline(40, color='#f5a524', linestyle=':', linewidth=1.2, alpha=0.7, label='เกณฑ์ความเสี่ยงปานกลาง (≥40)')
ax1_twin.set_ylabel('คะแนนเฉลี่ย (Score)', fontsize=11, fontweight='bold', color='#6366f1')
ax1_twin.set_ylim(15, 85)
ax1_twin.legend(loc='upper right', framealpha=0.9)

# Subplot 2: Behavioral Risk Comparison (Speeding vs Fatigue vs Harsh Brake)
ax2.plot(df['date_dt'], df['SPEEDING'], color='#ef4444', linewidth=2, label='ขับเร็วเกินกำหนด (Speeding)', marker='s', markersize=3)
ax2.plot(df['date_dt'], df['HARSH_BRAKE'], color='#f97316', linewidth=1.8, label='เบรกกะทันหัน (Harsh Brake)', marker='^', markersize=3)
ax2.plot(df['date_dt'], df['FATIGUE'], color='#8b5cf6', linewidth=1.8, label='ง่วง / อ่อนล้า (Fatigue)', marker='d', markersize=3)
ax2.set_ylabel('จำนวนครั้งตรวจพบ', fontsize=11, fontweight='bold', color='#1c2433')
ax2.set_title('2. การตรวจจับพฤติกรรมเสี่ยงหลัก 3 ด้าน (Speeding vs Harsh Brake vs Fatigue)', fontsize=13, fontweight='bold', pad=10)
ax2.grid(True, linestyle='--', alpha=0.4)
ax2.legend(loc='upper left', framealpha=0.9)

# Subplot 3: Total Trips vs Critical Events (High Severity)
ax3.bar(df['date_dt'], df['total_trips'], width=0.6, color='#94a3b8', alpha=0.7, label='จำนวนทริปรวม (Total Trips)')
ax3.set_ylabel('เที่ยววิ่ง (Trips)', fontsize=11, fontweight='bold', color='#475569')
ax3.set_title('3. จำนวนทริปวิ่งทั้งหมด vs เหตุการณ์อันตรายระดับวิกฤต (Critical High Severity Events)', fontsize=13, fontweight='bold', pad=10)
ax3.grid(axis='y', linestyle='--', alpha=0.4)

ax3_twin = ax3.twinx()
ax3_twin.plot(df['date_dt'], df['events_high_sev'], color='#b91c1c', linewidth=2, marker='*', markersize=6, label='เหตุการณ์ระดับวิกฤต (High Severity)')
ax3_twin.set_ylabel('จำนวนเหตุการณ์วิกฤต', fontsize=11, fontweight='bold', color='#b91c1c')
ax3_twin.legend(loc='upper right', framealpha=0.9)
ax3.legend(loc='upper left', framealpha=0.9)

# X-axis formatting
ax3.xaxis.set_major_locator(mdates.DayLocator(interval=3))
ax3.xaxis.set_major_formatter(mdates.DateFormatter('%d %b'))
plt.xticks(rotation=45, ha='right', fontsize=9)
plt.xlabel('วันที่ (2026-08-22 ถึง 2026-10-12)', fontsize=11, fontweight='bold', labelpad=10)

plt.tight_layout()
png_out = OUT_DIR / "daily_safety_overview_52days.png"
plt.savefig(png_out, dpi=200, bbox_inches='tight')
plt.close()
print(f"[1/2] Generated static chart: {png_out}")

# -----------------------------------------------------------------------------
# 2. Plotly Interactive HTML Dashboard (Multi-trace, Zoomable, Tooltips)
# -----------------------------------------------------------------------------
fig_int = make_subplots(
    rows=3, cols=1,
    shared_xaxes=True,
    vertical_spacing=0.08,
    subplot_titles=(
        "<b>1. สัดส่วนทริปตามระดับความเสี่ยง (Stacked Bar) และ Risk Score เฉลี่ย</b>",
        "<b>2. แนวโน้มพฤติกรรมเสี่ยง 3 ด้านหลัก (Speeding, Harsh Brake, Fatigue)</b>",
        "<b>3. ปริมาณการวิ่งของกองรถ (Total Trips) และเหตุการณ์ระดับวิกฤต (Critical Severity)</b>"
    ),
    specs=[[{"secondary_y": True}], [{"secondary_y": False}], [{"secondary_y": True}]]
)

# Row 1: Stacked Bar of Low/Med/High + Risk Score line
fig_int.add_trace(go.Bar(name='เสี่ยงต่ำ (Low)', x=df['date'], y=df['risk_low'], marker_color='#2fb36d'), row=1, col=1, secondary_y=False)
fig_int.add_trace(go.Bar(name='เสี่ยงปานกลาง (Medium)', x=df['date'], y=df['risk_medium'], marker_color='#f5a524'), row=1, col=1, secondary_y=False)
fig_int.add_trace(go.Bar(name='เสี่ยงสูง (High)', x=df['date'], y=df['risk_high'], marker_color='#e5484d'), row=1, col=1, secondary_y=False)
fig_int.add_trace(go.Scatter(name='Risk Score เฉลี่ย', x=df['date'], y=df['avg_risk_score'], mode='lines+markers', line=dict(color='#6366f1', width=3)), row=1, col=1, secondary_y=True)

# Row 2: 3 Risk behaviors
fig_int.add_trace(go.Scatter(name='ขับเร็ว (Speeding)', x=df['date'], y=df['SPEEDING'], mode='lines+markers', line=dict(color='#ef4444', width=2.5)), row=2, col=1)
fig_int.add_trace(go.Scatter(name='เบรกกระทันหัน (Harsh Brake)', x=df['date'], y=df['HARSH_BRAKE'], mode='lines+markers', line=dict(color='#f97316', width=2)), row=2, col=1)
fig_int.add_trace(go.Scatter(name='ง่วง/อ่อนล้า (Fatigue)', x=df['date'], y=df['FATIGUE'], mode='lines+markers', line=dict(color='#8b5cf6', width=2)), row=2, col=1)

# Row 3: Total trips vs Critical events
fig_int.add_trace(go.Bar(name='จำนวนทริปทั้งหมด', x=df['date'], y=df['total_trips'], marker_color='#94a3b8'), row=3, col=1, secondary_y=False)
fig_int.add_trace(go.Scatter(name='เหตุการณ์วิกฤต (Critical High)', x=df['date'], y=df['events_high_sev'], mode='lines+markers', line=dict(color='#b91c1c', width=2.5)), row=3, col=1, secondary_y=True)

fig_int.update_layout(
    title_text="<b>📊 Driver Safety Timeseries Dashboard (52 Days Overview)</b>",
    barmode='stack',
    template='plotly_white',
    height=950,
    hovermode='x unified',
    legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1)
)

fig_int.update_yaxes(title_text="จำนวนทริป (เที่ยว)", row=1, col=1, secondary_y=False)
fig_int.update_yaxes(title_text="คะแนนเฉลี่ย (0-100)", row=1, col=1, secondary_y=True)
fig_int.update_yaxes(title_text="จำนวนครั้งที่ตรวจพบ", row=2, col=1)
fig_int.update_yaxes(title_text="จำนวนเที่ยววิ่ง", row=3, col=1, secondary_y=False)
fig_int.update_yaxes(title_text="จำนวนเหตุการณ์วิกฤต", row=3, col=1, secondary_y=True)

html_out = OUT_DIR / "interactive_dashboard_52days.html"
fig_int.write_html(str(html_out), include_plotlyjs='cdn')
print(f"[2/2] Generated interactive HTML chart: {html_out}")
