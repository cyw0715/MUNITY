from fastapi import WebSocket
from typing import Dict
import logging

logger = logging.getLogger(__name__)


class WebSocketManager:
    """WebSocket 连接管理器，维护用户连接和消息推送"""

    def __init__(self):
        # { user_id: [WebSocket, ...] }
        self.active_connections: Dict[int, list[WebSocket]] = {}
        # { user_id: set of committee_ids }
        self.user_committees: Dict[int, set[int]] = {}

    async def connect(self, websocket: WebSocket, user_id: int, committee_id: int = None, committee_ids: list[int] = None):
        await websocket.accept()
        if user_id not in self.active_connections:
            self.active_connections[user_id] = []
        self.active_connections[user_id].append(websocket)
        self.user_committees[user_id] = set(committee_ids or ([committee_id] if committee_id else []))
        logger.info(f"WebSocket 用户 {user_id} 已连接 (共 {self._total_connections()} 个连接)")

    def refresh_user(self, user_id, committees):
        if user_id in self.active_connections:
            self.user_committees[user_id] = set(committees)

    def forget_user(self, user_id):
        self.active_connections.pop(user_id, None)
        self.user_committees.pop(user_id, None)

    def remove_committee(self, committee_id):
        for rooms in list(self.user_committees.values()):
            rooms.discard(committee_id)

    def disconnect(self, websocket: WebSocket, user_id: int):
        if user_id in self.active_connections:
            self.active_connections[user_id] = [
                conn for conn in self.active_connections[user_id]
                if conn != websocket
            ]
            if not self.active_connections[user_id]:
                del self.active_connections[user_id]
                if user_id in self.user_committees:
                    del self.user_committees[user_id]
        logger.info(f"WebSocket 用户 {user_id} 已断开 (剩余 {self._total_connections()} 个连接)")

    def _total_connections(self) -> int:
        return sum(len(conns) for conns in self.active_connections.values())

    async def send_to_user(self, user_id: int, message: dict):
        """向指定用户的所有连接发送消息"""
        if user_id not in self.active_connections:
            return
        dead_connections = []
        for conn in self.active_connections[user_id]:
            try:
                await conn.send_json(message)
            except Exception:
                dead_connections.append(conn)
        for conn in dead_connections:
            self.disconnect(conn, user_id)

    async def send_to_delegation(self, delegation_id: int, message: dict, db_session=None):
        """向指定代表团的所有成员发送消息"""
        if db_session:
            from models.user import User
            members = db_session.query(User).filter(
                User.delegation_id == delegation_id,
                User.role == "delegate"
            ).all()
            for member in members:
                await self.send_to_user(member.id, message)

    async def send_to_committee_staff(self, committee_id: int, message: dict, db_session=None):
        """向指定委员会的所有学团成员发送消息"""
        if db_session:
            from models.user import User
            from sqlalchemy import text
            # 通过 staff_committees 关联表查询多委员会学团
            with db_session.bind.connect() as conn:
                result = conn.execute(
                    text("SELECT staff_id FROM staff_committees WHERE committee_id = :cid"),
                    {"cid": committee_id}
                )
                staff_ids = [row[0] for row in result]
            # 也兼容旧 committee_id 字段
            old_staff = db_session.query(User).filter(
                User.committee_id == committee_id,
                User.role.in_(["staff", "admin"])
            ).all()
            all_ids = set(staff_ids) | {s.id for s in old_staff}
            for sid in all_ids:
                await self.send_to_user(sid, message)

    async def broadcast_committee(self, committee_id: int, message: dict):
        """向指定委员会的所有在线用户广播"""
        for uid, committees in list(self.user_committees.items()):
            if committee_id in committees:
                await self.send_to_user(uid, {**message, "committee_id": committee_id})

    async def send_to_committee_members(self, committee_id: int, message: dict, db_session=None):
        """向指定委员会的所有用户广播（通过数据库查询，不依赖 WS 注册的 committee）"""
        if db_session:
            from models.user import User
            from sqlalchemy import text
            # 查 staff_committees 关联表
            with db_session.bind.connect() as conn:
                result = conn.execute(
                    text("SELECT staff_id FROM staff_committees WHERE committee_id = :cid"),
                    {"cid": committee_id}
                )
                staff_ids = [row[0] for row in result]
            # 查旧 committee_id 字段
            old_members = db_session.query(User).filter(
                User.committee_id == committee_id
            ).all()
            all_ids = set(staff_ids) | {m.id for m in old_members}
            for mid in all_ids:
                await self.send_to_user(mid, message)

    async def broadcast(self, message: dict):
        """向所有在线用户广播"""
        for uid in list(self.active_connections.keys()):
            await self.send_to_user(uid, message)


# 全局单例
ws_manager = WebSocketManager()
