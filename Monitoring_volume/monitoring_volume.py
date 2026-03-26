import requests
import pandas as pd
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import time

class BinanceSurgeMonitor:
    def __init__(self, bot_token, chat_id="", surge_threshold=1.5, limit=80, sleep_seconds=1800):
        """
        初始化监控机器人配置
        :param bot_token: Telegram Bot Token
        :param chat_id: 你的 Telegram Chat ID（为空时尝试自动获取）
        :param surge_threshold: 异动报警倍数阈值
        :param limit: 获取的头部活跃币种数量
        :param sleep_seconds: 每次扫描的休眠间隔（秒）
        """
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.surge_threshold = surge_threshold
        self.limit = limit
        self.sleep_seconds = sleep_seconds
        
        self.base_url = "https://fapi.binance.com"
        self.max_workers = 20  # 线程池最大并发数

    def resolve_chat_id(self):
        """尝试自动从 Telegram 获取你的个人 Chat ID"""
        if self.chat_id:
            return self.chat_id
            
        print("正在尝试自动获取你的 Telegram 账号 ID...")
        try:
            url = f"https://api.telegram.org/bot{self.bot_token}/getUpdates"
            resp = requests.get(url, timeout=10).json()
            
            if resp.get("ok") and len(resp.get("result", [])) > 0:
                # 抓取最后一条消息的发送者 ID
                self.chat_id = str(resp["result"][-1]["message"]["chat"]["id"])
                print(f"✅ 成功获取你的 Chat ID: {self.chat_id}")
                return self.chat_id
            else:
                print("❌ 获取失败！")
                print("👉 原因：你还没有在 Telegram 里给机器人发消息，或者记录已被读取。")
                return None
        except Exception as e:
            print(f"网络请求失败 (可能需要代理): {e}")
            return None

    def get_top_usdt_symbols(self):
        """获取全网热门 USDT 合约交易对"""
        try:
            url = f"{self.base_url}/fapi/v1/ticker/24hr"
            response = requests.get(url, timeout=10)
            data = response.json()
            
            usdt_pairs = [item for item in data if item['symbol'].endswith('USDT')]
            usdt_pairs.sort(key=lambda x: float(x['quoteVolume']), reverse=True)
            return [item['symbol'] for item in usdt_pairs[:self.limit]]
        except Exception as e:
            print(f"获取全市场数据失败: {e}")
            return []

    def fetch_klines(self, symbol):
        """获取单个币种的 1H K线数据并计算异动比例"""
        try:
            url = f"{self.base_url}/fapi/v1/klines?symbol={symbol}&interval=1h&limit=25"
            response = requests.get(url, timeout=10)
            data = response.json()
            
            if not isinstance(data, list) or len(data) < 25:
                return None
                
            df = pd.DataFrame(data)
            volumes = df[7].astype(float).values
            
            last_complete_hour_vol = volumes[-2]
            avg_24h_vol = volumes[:-1].mean()
            
            last_1h_open = float(df[1].values[-2])
            last_1h_close = float(df[4].values[-2])
            price_change_1h = ((last_1h_close - last_1h_open) / last_1h_open) * 100
            
            surge_ratio = (last_complete_hour_vol / avg_24h_vol) if avg_24h_vol > 0 else 1
            
            return {
                "Symbol": symbol,
                "Last_1H_Volume(USDT)": last_complete_hour_vol,
                "Price_Change_1H(%)": price_change_1h,
                "Avg_1H_Volume(USDT)": avg_24h_vol,
                "Surge_Ratio": surge_ratio,
                "Current_Price": float(df[4].values[-1])
            }
        except Exception:
            return None

    def get_market_surge_data(self, symbols):
        """使用多线程并发拉取所有市场数据"""
        results = []
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = [executor.submit(self.fetch_klines, sym) for sym in symbols]
            for future in futures:
                res = future.result()
                if res:
                    results.append(res)
        return pd.DataFrame(results)

    def send_telegram_alert(self, df_surge):
        """将警报消息推送到 Telegram"""
        if not self.chat_id:
            return

        msg = "🚨 **币安合约 1H 交易量异动** 🚨\n\n"
        for _, row in df_surge.iterrows():
            msg += f"🔥 **{row['Symbol']}**\n"
            msg += f"• 异动倍数: `{row['Surge_Ratio']:.2f}x`\n"
            sign = "+" if row['Price_Change_1H(%)'] > 0 else ""
            msg += f"• 1H涨跌幅: `{sign}{row['Price_Change_1H(%)']:.2f}%`\n"
            msg += f"• 1H交易量: `{row['Last_1H_Volume(USDT)']/1000000:.1f}M USDT`\n"
            msg += f"• 当前价格: `{row['Current_Price']}`\n\n"
            
        msg += f"⏰ 扫描时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
        
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": msg,
            "parse_mode": "Markdown"
        }
        
        try:
            resp = requests.post(url, json=payload, timeout=10)
            if resp.status_code == 200:
                print(f"[{datetime.now().strftime('%H:%M:%S')}] 🚀 成功将预警推送到你的 Telegram！")
            else:
                print(f"推送失败，Telegram 返回: {resp.text}")
        except Exception as e:
            print(f"发送 Telegram 消息失败: {e}")

    def run(self):
        """运行监控机器人的主循环"""
        print("========================================")
        print("🤖 币安异动监控 -> Telegram 机器人已启动")
        print("========================================")
        
        # 启动时先测试获取一遍 ID
        if not self.resolve_chat_id():
            return

        while True:
            print(f"[{datetime.now().strftime('%H:%M:%S')}] 正在全网拉取 K 线数据...")
            top_symbols = self.get_top_usdt_symbols()
            
            if top_symbols:
                df = self.get_market_surge_data(top_symbols)
                if not df.empty:
                    df_alert = df[df["Surge_Ratio"] >= self.surge_threshold]
                    
                    if not df_alert.empty:
                        df_alert = df_alert.sort_values(by="Surge_Ratio", ascending=False).head(8)
                        self.send_telegram_alert(df_alert)
                    else:
                        print(f"[{datetime.now().strftime('%H:%M:%S')}] 市场平静，暂无异动超过 {self.surge_threshold} 倍的币种。")
            
            print(f"扫描完毕，机器人休眠 {self.sleep_seconds/60} 分钟...\n")
            time.sleep(self.sleep_seconds)

if __name__ == "__main__":
    # ==========================================
    # === 🚀 实例化并运行监控机器人 🚀 ===
    # ==========================================
    
    # 在这里传入你的参数进行配置
    monitor = BinanceSurgeMonitor(
        bot_token="8246830735:AAHcUdemyYmjrQOQg4Ov90qYXxjogb0NeUs", 
        chat_id="8158514624",         # 你的固定 Chat ID
        surge_threshold=1.5,          # 触发报警的异动倍数
        limit=80,                     # 监控全网前 80 大活跃币种
        sleep_seconds=1800            # 每 1800 秒 (30分钟) 扫描一次
    )
    
    # 开始运行
    monitor.run()