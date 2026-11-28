"""业务路由汇总：静态专用路由必须在通用动态资源路由之前注册，
否则 ``/api/{module}/{entry_id}`` 会抢先匹配 /api/weighing/... 这类路径。"""
from __future__ import annotations

from app.routers import resource, pipeline_routes, weighing_routes

ROUTERS = [weighing_routes, resource, pipeline_routes]
