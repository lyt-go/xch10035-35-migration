"""业务路由汇总：跨模块路由必须优先注册，避免被动态/{module}路由抢先匹配。"""
from app.routers import cross_module, plaque, resource

ROUTERS = [cross_module, plaque, resource]
