"""
SarcNeuro Edge 服务管理器
负责启动、管理和与 SarcNeuro Edge 独立服务通信
"""
import subprocess
import requests
import time
import os
import sys
import threading
import logging
import json
from pathlib import Path
from typing import Dict, Any, Optional, List
from datetime import datetime

# 配置文件读取
import configparser
import os

def load_config():
    """加载配置文件"""
    config = configparser.ConfigParser()
    
    # 默认配置
    defaults = {
        'enable_debug': 'false',
        'show_console': 'false', 
        'verbose_logging': 'false',
        'save_logs': 'true',
        'reports_dir': 'reports',
        'logs_dir': 'logs',
        'service_port': '8000',
        'startup_timeout': '60'
    }
    
    # 尝试读取配置文件
    config_file = 'config.ini'
    if os.path.exists(config_file):
        config.read(config_file, encoding='utf-8')
    
    # 获取配置值，如果不存在则使用默认值
    cfg = {}
    for key, default_value in defaults.items():
        if key.startswith('enable_') or key.startswith('show_') or key.startswith('verbose_') or key.startswith('save_'):
            cfg[key] = config.getboolean('DEBUG', key.replace('_', '_'), fallback=default_value.lower() == 'true')
        elif key.endswith('_port') or key.endswith('_timeout'):
            cfg[key] = config.getint('SARCNEURO' if 'service_' in key or 'startup_' in key else 'PATHS', 
                                   key, fallback=int(default_value))
        else:
            cfg[key] = config.get('PATHS', key, fallback=default_value)
    
    return cfg

# 加载配置
app_config = load_config()

# 配置日志
if app_config['save_logs']:
    log_dir = app_config['logs_dir']
    os.makedirs(log_dir, exist_ok=True)
    log_file = os.path.join(log_dir, "sarcneuro_debug.log")
    
    handlers = [logging.FileHandler(log_file, encoding='utf-8')]
    if app_config['verbose_logging']:
        handlers.append(logging.StreamHandler())
    
    logging.basicConfig(
        level=logging.DEBUG if app_config['enable_debug'] else logging.INFO,
        format='%(asctime)s [%(levelname)s] %(message)s',
        handlers=handlers
    )
else:
    logging.basicConfig(level=logging.CRITICAL)  # 基本禁用日志

logger = logging.getLogger(__name__)

class SarcNeuroEdgeService:
    """SarcNeuro Edge 服务管理器"""
    
    def __init__(self, port: int = None, service_dir: str = "sarcneuro-edge"):
        self.port = port or app_config['service_port']
        
        # 处理打包后的路径问题
        if getattr(sys, 'frozen', False):
            # 打包后的环境
            base_path = Path(sys._MEIPASS)
            self.service_dir = base_path / service_dir
            # 在打包环境中，需要设置日志和数据目录到可写路径
            self.data_dir = Path.cwd() / "sarcneuro_data"
            self.data_dir.mkdir(exist_ok=True)
        else:
            # 开发环境
            directory = Path(service_dir)
            self.service_dir = (directory if directory.is_dir() else Path(__file__).parent / directory).resolve()
            self.data_dir = self.service_dir
            
        self.process = None
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.is_running = False
        self.startup_timeout = app_config['startup_timeout']
        self.health_check_interval = 30  # 30秒健康检查间隔
        self._monitor_thread = None
        self._server = None
        self._lifecycle_lock = threading.Lock()
        self._stop_requested = threading.Event()
        self._monitor_stop = threading.Event()
        self._pause_monitoring = False  # 暂停监控标志
        
        # 检查服务目录
        if not self.service_dir.exists():
            raise FileNotFoundError(f"SarcNeuro Edge 服务目录不存在: {self.service_dir}")
        
        # 检查关键文件
        standalone_script = self.service_dir / "standalone_upload.py"
        if not standalone_script.exists():
            raise FileNotFoundError(f"standalone_upload.py 不存在: {standalone_script}")
            
    def start_service(self) -> bool:
        with self._lifecycle_lock:
            self._stop_requested.clear()
            try:
                if self._check_service_health():
                    self.is_running = True
                    self._start_monitor()
                    return True
                self.is_running = False
                if self.process is not None:
                    self._stop_owned_server()
                if self._stop_requested.is_set():
                    return False
                if getattr(sys, "frozen", False):
                    os.environ["SARCNEURO_DATA_DIR"] = str(self.data_dir)
                    if str(self.service_dir) not in sys.path:
                        sys.path.insert(0, str(self.service_dir))
                    import uvicorn
                    from standalone_upload import app
                    config = uvicorn.Config(app, host="127.0.0.1", port=self.port,
                                            log_config=None, access_log=False, use_colors=False)
                    self._server = uvicorn.Server(config)
                    self.process = threading.Thread(target=self._server.run, daemon=True)
                    self.process.start()
                else:
                    cmd = [sys.executable, "-m", "uvicorn", "standalone_upload:app",
                           "--host", "127.0.0.1", "--port", str(self.port)]
                    self.process = subprocess.Popen(
                        cmd, cwd=self.service_dir, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
                deadline = time.monotonic() + self.startup_timeout
                while time.monotonic() < deadline and not self._stop_requested.is_set():
                    alive = (self.process.is_alive() if self._server is not None
                             else self.process.poll() is None)
                    if not alive:
                        break
                    if self._check_service_health():
                        self.is_running = True
                        self._start_monitor()
                        return True
                    self._stop_requested.wait(0.25)
                self._stop_owned_server()
            except Exception:
                logger.exception("启动本地分析服务失败")
                self._stop_owned_server()
            return False

    def _stop_owned_server(self):
        if self.process is None:
            return
        if self._server is not None:
            self._server.should_exit = True
            self.process.join(timeout=5)
            if self.process.is_alive():
                self._server.force_exit = True
                self.process.join(timeout=2)
            if self.process.is_alive():
                raise RuntimeError("本地分析服务线程尚未退出")
        elif self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self._server = None
        self.process = None

    def stop_service(self):
        self._stop_requested.set()
        with self._lifecycle_lock:
            self._monitor_stop.set()
            self.is_running = False
            self._stop_owned_server()

    def _request(self, method, url, **options):
        with requests.Session() as http:
            http.trust_env = False
            return http.request(method, url, **options)

    def _check_service_health(self) -> bool:
        """检查服务健康状态"""
        try:
            logger.debug(f"检查服务健康状态: {self.base_url}/health")
            # 缩短健康检查的超时时间到5秒
            response = self._request("GET", f"{self.base_url}/health", timeout=5)
            logger.debug(f"健康检查响应: 状态码={response.status_code}")
            
            if response.status_code == 200:
                data = response.json()
                logger.debug(f"健康检查数据: {data}")
                is_healthy = data.get("status") == "healthy"
                if not is_healthy:
                    logger.warning(f"服务状态不健康: {data.get('status')}")
                return is_healthy
            else:
                logger.warning(f"健康检查返回错误状态码: {response.status_code}")
                return False
                
        except requests.exceptions.ConnectionError as e:
            logger.debug(f"连接错误: {e}")
            return False
        except requests.exceptions.Timeout as e:
            logger.debug(f"请求超时: {e}")
            return False
        except Exception as e:
            logger.debug(f"健康检查失败: {e}")
            return False
    
    def _start_monitor(self):
        if self._monitor_thread and self._monitor_thread.is_alive() and not self._monitor_stop.is_set():
            return
        self._monitor_stop = threading.Event()
        self._monitor_thread = threading.Thread(target=self._monitor_service,
                                                args=(self._monitor_stop,), daemon=True)
        self._monitor_thread.start()

    def _monitor_service(self, stop):
        failures = 0
        while not stop.wait(self.health_check_interval):
            if self._pause_monitoring:
                continue
            if self._check_service_health():
                failures = 0
            else:
                failures += 1
                if failures >= 5:
                    if not stop.is_set():
                        self.is_running = False
                    return

    def analyze_data(
        self, 
        csv_data: str, 
        patient_info: Dict[str, Any],
        test_type: str = "COMPREHENSIVE"
    ) -> Optional[Dict[str, Any]]:
        """
        发送数据进行分析
        
        Args:
            csv_data: CSV格式的压力数据
            patient_info: 患者信息字典
            test_type: 测试类型
            
        Returns:
            分析结果字典或None
        """
        if not self.is_running:
            logger.error("服务未运行，无法进行分析")
            return None
        
        try:
            logger.info(f"发送数据分析请求 - 患者: {patient_info.get('name', '未知')}")
            
            # 暂停监控，避免在AI分析期间进行健康检查
            self._pause_monitoring = True
            logger.debug("已暂停服务监控，开始AI分析")
            
            # 构建请求数据
            request_data = {
                "patient_info": patient_info,
                "test_type": test_type,
                "test_mode": "UPLOAD",
                "csv_data": csv_data
            }
            
            # 发送请求
            response = self._request("POST",
                f"{self.base_url}/api/analysis/analyze",
                json=request_data,
                timeout=180,  # 增加到3分钟超时
                headers={"Content-Type": "application/json"}
            )
            
            if response.status_code == 200:
                result = response.json()
                logger.info(f"分析完成 - 评分: {result.get('data', {}).get('overall_score', 'N/A')}")
                return result
            else:
                logger.error(f"分析请求失败: HTTP {response.status_code}")
                logger.error(f"响应内容: {response.text}")
                return None
                
        except requests.exceptions.Timeout:
            logger.error("分析请求超时")
            return None
        except requests.exceptions.RequestException as e:
            logger.error(f"分析请求异常: {e}")
            return None
        except Exception as e:
            logger.error(f"分析过程出错: {e}")
            return None
        finally:
            # 恢复监控
            self._pause_monitoring = False
            logger.debug("已恢复服务监控")
    
    def get_analysis_result(self, analysis_id: int) -> Optional[Dict[str, Any]]:
        """获取分析结果详情"""
        if not self.is_running:
            return None
        
        try:
            response = self._request("GET",
                f"{self.base_url}/api/analysis/results/{analysis_id}",
                timeout=10
            )
            
            if response.status_code == 200:
                return response.json()
            else:
                logger.error(f"获取分析结果失败: HTTP {response.status_code}")
                return None
                
        except Exception as e:
            logger.error(f"获取分析结果出错: {e}")
            return None
    
    def get_service_status(self) -> Dict[str, Any]:
        """获取服务状态"""
        status = {
            "is_running": self.is_running,
            "port": self.port,
            "base_url": self.base_url,
            "process_id": getattr(self.process, "pid", None)
        }
        
        if self.is_running:
            try:
                response = self._request("GET", f"{self.base_url}/health", timeout=5)
                if response.status_code == 200:
                    status["service_info"] = response.json()
            except:
                pass
        
        return status
    
    def test_connection(self) -> bool:
        """测试服务连接"""
        if not self.is_running:
            return False
        
        try:
            response = self._request("GET", f"{self.base_url}/health", timeout=5)
            return response.status_code == 200
        except:
            return False
    
    def __enter__(self):
        """上下文管理器入口"""
        self.start_service()
        return self
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        """上下文管理器退出"""
        self.stop_service()

# 全局服务实例
_service_instance = None
_service_started = False  # 添加标记，表示是否已尝试启动服务

def get_sarcneuro_service(port: int = 8000) -> SarcNeuroEdgeService:
    """获取全局服务实例"""
    global _service_instance, _service_started
    
    if _service_instance is None:
        _service_instance = SarcNeuroEdgeService(port=port)
    
    # 如果服务实例存在但未启动过，尝试启动
    if not _service_started and not _service_instance.is_running:
        logger.info("首次获取服务实例，尝试启动服务...")
        _service_started = _service_instance.start_service()
    
    return _service_instance

def test_service():
    """测试服务功能"""
    print("测试 SarcNeuro Edge 服务...")
    
    service = SarcNeuroEdgeService(port=8001)
    
    try:
        # 启动服务
        print("启动服务...")
        if service.start_service():
            print("✅ 服务启动成功")
            
            # 测试连接
            print("测试连接...")
            if service.test_connection():
                print("✅ 服务连接正常")
                
                # 获取状态
                status = service.get_service_status()
                print(f"✅ 服务状态: {json.dumps(status, indent=2, ensure_ascii=False)}")
                
            else:
                print("❌ 服务连接失败")
        else:
            print("❌ 服务启动失败")
            
    except Exception as e:
        print(f"❌ 测试过程出错: {e}")
        
    finally:
        # 停止服务
        print("停止服务...")
        service.stop_service()
        print("✅ 服务已停止")

if __name__ == "__main__":
    test_service()
