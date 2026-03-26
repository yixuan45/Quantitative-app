import requests
import pandas as pd
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import time
import os

os.environ["http_proxy"] = "http://127.0.0.1:7890"
os.environ["https_proxy"] = "http://127.0.0.1:7890"

class WhaleSurgeMonitor:
    def __init__(self, bot_token, chat_id="", sleep_seconds=120):
        """
        初始化庄家控盘监控机器人
        :param bot_token: Telegram Bot Token
        :param chat_id: 你的 Telegram Chat ID
        :param sleep_seconds: 每次扫描的休眠间隔（默认120秒/2分钟）
        """
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.sleep_seconds = sleep_seconds
        
        self.base_url = "https://fapi.binance.com"
        self.max_workers = 15  # 适当降低并发，防止请求过于密集触发币安风控
        
        # 1B USDT (10亿)
        self.target_daily_volume = 1_000_000_000 
        # 1B 均摊到每天1440分钟，每分钟的标准线 (约 694,444.44 USDT)
        self.minute_vol_standard = self.target_daily_volume / (24 * 60)

    def resolve_chat_id(self):
        """尝试自动从 Telegram 获取你的个人 Chat ID"""
        if self.chat_id:
            return self.chat_id
        try:
            url = f"https://api.telegram.org/bot{self.bot_token}/getUpdates"
            resp = requests.get(url, timeout=10).json()
            if resp.get("ok") and len(resp.get("result", [])) > 0:
                self.chat_id = str(resp["result"][-1]["message"]["chat"]["id"])
                print(f"✅ 成功获取你的 Chat ID: {self.chat_id}")
                return self.chat_id
        except Exception as e:
            print(f"获取 Chat ID 失败: {e}")
        return None

    def get_all_usdt_symbols(self):
        """获取全网所有活跃的 USDT 合约交易对（不限制数量，寻找所有潜在小币）"""
        try:
            url = f"{self.base_url}/fapi/v1/ticker/24hr"
            response = requests.get(url, timeout=10)
            data = response.json()
            # 过滤出USDT交易对
            return [item['symbol'] for item in data if item['symbol'].endswith('USDT')]
        except Exception as e:
            print(f"获取市场币种失败: {e}")
            return []

    def analyze_symbol(self, symbol):
        """分析单个币种是否符合庄家控盘逻辑"""
        try:
            # 1. 获取日线数据 (limit=2，包含昨天完整的一天和今天未走完的一天)
            url_1d = f"{self.base_url}/fapi/v1/klines?symbol={symbol}&interval=1d&limit=2"
            res_1d = requests.get(url_1d, timeout=10).json()
            
            if not isinstance(res_1d, list) or len(res_1d) < 2:
                return None
                
            yesterday_vol = float(res_1d[0][7]) # 索引0是昨天，7是计价货币(USDT)交易量
            
            # 规则一：前一天的交易量不能达到 1B
            if yesterday_vol >= self.target_daily_volume:
                return None

            # 2. 获取近 60 分钟的 1m K线数据
            url_1m = f"{self.base_url}/fapi/v1/klines?symbol={symbol}&interval=1m&limit=60"
            res_1m = requests.get(url_1m, timeout=10).json()
            
            if not isinstance(res_1m, list) or len(res_1m) < 60:
                return None
                
            df = pd.DataFrame(res_1m)
            volumes = df[7].astype(float) # 每分钟的 USDT 交易量
            opens = df[1].astype(float)   # 开盘价
            closes = df[4].astype(float)  # 收盘价
            
            # 规则二：近60分钟内，达到每分钟标准的分钟数
            meet_standard_count = (volumes >= self.minute_vol_standard).sum()
            
            # 要求达到标准的分钟数超过 50% (即 > 30分钟)
            if meet_standard_count > 30:
                price_open_60m = opens.iloc[0]
                price_close_now = closes.iloc[-1]
                price_change_pct = ((price_close_now - price_open_60m) / price_open_60m) * 100
                
                # 规则三：价格在上涨
                if price_change_pct > 0:
                    total_vol_60m = volumes.sum()
                    return {
                        "Symbol": symbol,
                        "Vol_60m_USDT": total_vol_60m,
                        "Price_Trend_60m": price_change_pct,
                        "Meet_Count": meet_standard_count,
                        "Yesterday_Vol": yesterday_vol
                    }
            return None
            
        except Exception:
            # 忽略单个币种的请求错误，防止中断整体流程
            return None

    def get_whale_surge_data(self, symbols):
        """使用多线程并发分析所有币种"""
        results = []
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = [executor.submit(self.analyze_symbol, sym) for sym in symbols]
            for future in futures:
                res = future.result()
                if res:
                    results.append(res)
        return pd.DataFrame(results)

    def send_telegram_alert(self, df_alert):
        """推送符合特征的币种到 Telegram"""
        if not self.chat_id:
            return

        msg = "🚨 **庄家控盘/异动拉升 预警** 🚨\n\n"
        for _, row in df_alert.iterrows():
            msg += f"🔥 **{row['Symbol']}**\n"
            msg += f"• 近60分钟交易量: `{row['Vol_60m_USDT']/1000000:.2f}M USDT`\n"
            msg += f"• 近60分钟价格趋势: `+{row['Price_Trend_60m']:.2f}%` 📈\n"
            msg += f"• 达标分钟数(>69.4w): `{row['Meet_Count']} / 60`\n"
            msg += f"• 昨日总交易量: `{row['Yesterday_Vol']/1000000000:.3f}B`\n\n"
            
        msg += f"⏰ 扫描时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
        
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": msg,
            "parse_mode": "Markdown"
        }
        
        try:
            requests.post(url, json=payload, timeout=10)
            print(f"[{datetime.now().strftime('%H:%M:%S')}] 🚀 预警已推送！")
        except Exception as e:
            print(f"发送 Telegram 消息失败: {e}")

    def run(self):
        """主循环"""
        print("========================================")
        print("🐋 寻找庄家控盘 -> Telegram 机器人已启动")
        print("设定: 昨日量<1B, 过去60分钟有过半时间每分钟放量>69.4w, 且价格上涨")
        print("========================================")
        
        if not self.resolve_chat_id():
            print("请先向机器人发送一条消息并配置好 Token。")
            return

        while True:
            start_time = time.time()
            print(f"[{datetime.now().strftime('%H:%M:%S')}] 开始全市场扫描...")
            
            all_symbols = self.get_all_usdt_symbols()
            if all_symbols:
                df_alert = self.get_whale_surge_data(all_symbols)
                
                if not df_alert.empty:
                    # 按照 60分钟涨幅 降序排列
                    df_alert = df_alert.sort_values(by="Price_Trend_60m", ascending=False)
                    self.send_telegram_alert(df_alert)
                else:
                    print(f"[{datetime.now().strftime('%H:%M:%S')}] 当前未发现符合庄家控盘特征的币种。")
            
            cost_time = time.time() - start_time
            sleep_time = max(0, self.sleep_seconds - cost_time)
            print(f"扫描耗时 {cost_time:.1f} 秒，休眠 {sleep_time:.1f} 秒等待下一次扫描...\n")
            time.sleep(sleep_time)

if __name__ == "__main__":
    monitor = WhaleSurgeMonitor(
        bot_token="8246830735:AAHcUdemyYmjrQOQg4Ov90qYXxjogb0NeUs", 
        chat_id="8158514624",       
        sleep_seconds=120           # 每 120 秒 (2分钟) 监控一次
    )
    monitor.run()