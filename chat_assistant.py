#!/usr/bin/env python3
"""
Multi-platform Chat Assistant
Monitors RocketChat, Telegram, and Microsoft Teams for messages
"""

import os
import csv
import json
import time
import threading
from datetime import datetime
from typing import Optional
from dotenv import load_dotenv
import requests
import msal

load_dotenv()

CSV_FILE = "messages_report.csv"
CSV_LOCK = threading.Lock()


def init_csv():
    """Initialize CSV file with headers if it doesn't exist"""
    if not os.path.exists(CSV_FILE):
        with open(CSV_FILE, 'w', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            writer.writerow([
                'timestamp', 'platform', 'chat_type', 'chat_name',
                'sender', 'message', 'is_mention'
            ])


def append_to_csv(row: list):
    """Thread-safe append to CSV file"""
    with CSV_LOCK:
        with open(CSV_FILE, 'a', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            writer.writerow(row)


def parse_names_array(env_value: str) -> list:
    """Parse JSON array from environment variable"""
    try:
        return json.loads(env_value)
    except (json.JSONDecodeError, TypeError):
        return []


def contains_mention(text: str, username: str, names: list) -> bool:
    """Check if message contains username or any of the names"""
    if not text:
        return False
    text_lower = text.lower()
    if username and username.lower() in text_lower:
        return True
    for name in names:
        if name.lower() in text_lower:
            return True
    return False


class RocketChatMonitor:
    """Monitor RocketChat for new messages"""
    
    def __init__(self):
        self.url = os.getenv('ROCKETCHAT_URL', '').rstrip('/')
        self.token = os.getenv('ROCKETCHAT_TOKEN', '')
        self.user_id = os.getenv('ROCKETCHAT_USER_ID', '')
        self.my_username = os.getenv('ROCKETCHAT_MY_USERNAME', '')
        self.my_names = parse_names_array(os.getenv('ROCKETCHAT_MY_NAMES', '[]'))
        self.check_interval = int(os.getenv('ROCKETCHAT_CHECK_INTERVAL_SECONDS', '30'))
        self.last_check_time = datetime.utcnow().isoformat() + 'Z'
        self.enabled = bool(self.url and self.token and self.user_id)
        
    def get_headers(self) -> dict:
        return {
            'X-Auth-Token': self.token,
            'X-User-Id': self.user_id,
            'Content-Type': 'application/json'
        }
    
    def get_subscriptions(self) -> list:
        """Get all subscribed rooms"""
        try:
            response = requests.get(
                f"{self.url}/api/v1/subscriptions.get",
                headers=self.get_headers(),
                timeout=30
            )
            if response.status_code == 200:
                data = response.json()
                return data.get('update', [])
        except Exception as e:
            print(f"[RocketChat] Error getting subscriptions: {e}")
        return []
    
    def get_room_messages(self, room_id: str, room_type: str) -> list:
        """Get messages from a room since last check"""
        try:
            endpoint = f"{self.url}/api/v1/{'im' if room_type == 'd' else 'channels'}.messages"
            params = {
                'roomId': room_id,
                'query': json.dumps({'_updatedAt': {'$gt': {'$date': self.last_check_time}}})
            }
            response = requests.get(
                endpoint,
                headers=self.get_headers(),
                params=params,
                timeout=30
            )
            if response.status_code == 200:
                return response.json().get('messages', [])
        except Exception as e:
            print(f"[RocketChat] Error getting messages for room {room_id}: {e}")
        return []
    
    def check_messages(self):
        """Check for new messages"""
        if not self.enabled:
            return
            
        try:
            subscriptions = self.get_subscriptions()
            new_check_time = datetime.utcnow().isoformat() + 'Z'
            
            for sub in subscriptions:
                room_id = sub.get('rid', '')
                room_name = sub.get('name', 'Unknown')
                room_type = sub.get('t', '')  # 'd' for direct, 'c' for channel, 'p' for private
                
                is_direct = room_type == 'd'
                messages = self.get_room_messages(room_id, room_type)
                
                for msg in messages:
                    sender = msg.get('u', {}).get('username', 'Unknown')
                    text = msg.get('msg', '')
                    msg_time = msg.get('ts', '')
                    
                    # Skip own messages
                    if sender == self.my_username:
                        continue
                    
                    # For direct messages, always include
                    # For group messages, only include if mentioned
                    is_mention = contains_mention(text, self.my_username, self.my_names)
                    
                    if is_direct or is_mention:
                        chat_type = 'direct' if is_direct else 'group'
                        append_to_csv([
                            msg_time, 'RocketChat', chat_type, room_name,
                            sender, text, is_mention
                        ])
                        print(f"[RocketChat] New message from {sender} in {room_name}")
            
            self.last_check_time = new_check_time
            
        except Exception as e:
            print(f"[RocketChat] Error during check: {e}")
    
    def run(self):
        """Run the monitor loop"""
        if not self.enabled:
            print("[RocketChat] Disabled - missing configuration")
            return
            
        print(f"[RocketChat] Starting monitor (interval: {self.check_interval}s)")
        while True:
            self.check_messages()
            time.sleep(self.check_interval)


class TelegramMonitor:
    """Monitor Telegram for new messages"""
    
    def __init__(self):
        self.url = os.getenv('TELEGRAM_URL', 'https://api.telegram.org').rstrip('/')
        self.bot_token = os.getenv('TELEGRAM_BOT_TOKEN', '')
        self.my_username = os.getenv('TELEGRAM_MY_USERNAME', '')
        self.my_names = parse_names_array(os.getenv('TELEGRAM_MY_NAMES', '[]'))
        self.check_interval = int(os.getenv('TELEGRAM_CHECK_INTERVAL_SECONDS', '30'))
        self.last_update_id = 0
        self.enabled = bool(self.bot_token)
        self.initialized = False
    
    def get_api_url(self, method: str) -> str:
        return f"{self.url}/bot{self.bot_token}/{method}"
    
    def initialize(self):
        """Get latest update ID to skip old messages"""
        try:
            response = requests.get(
                self.get_api_url('getUpdates'),
                params={'limit': 1, 'offset': -1},
                timeout=30
            )
            if response.status_code == 200:
                data = response.json()
                updates = data.get('result', [])
                if updates:
                    self.last_update_id = updates[-1].get('update_id', 0)
                self.initialized = True
                print(f"[Telegram] Initialized with last_update_id: {self.last_update_id}")
        except Exception as e:
            print(f"[Telegram] Error initializing: {e}")
    
    def check_messages(self):
        """Check for new messages"""
        if not self.enabled:
            return
            
        if not self.initialized:
            self.initialize()
            return
            
        try:
            response = requests.get(
                self.get_api_url('getUpdates'),
                params={
                    'offset': self.last_update_id + 1,
                    'timeout': 10
                },
                timeout=40
            )
            
            if response.status_code != 200:
                print(f"[Telegram] API error: {response.status_code}")
                return
                
            data = response.json()
            updates = data.get('result', [])
            
            for update in updates:
                self.last_update_id = update.get('update_id', self.last_update_id)
                message = update.get('message') or update.get('channel_post')
                
                if not message:
                    continue
                
                chat = message.get('chat', {})
                chat_type = chat.get('type', '')  # private, group, supergroup, channel
                chat_name = chat.get('title') or chat.get('username') or chat.get('first_name', 'Unknown')
                
                sender_data = message.get('from', {})
                sender = sender_data.get('username') or sender_data.get('first_name', 'Unknown')
                
                text = message.get('text', '')
                msg_time = datetime.fromtimestamp(message.get('date', 0)).isoformat()
                
                is_direct = chat_type == 'private'
                is_mention = contains_mention(text, self.my_username, self.my_names)
                
                # Check for @mentions in entities
                entities = message.get('entities', [])
                for entity in entities:
                    if entity.get('type') == 'mention':
                        start = entity.get('offset', 0)
                        length = entity.get('length', 0)
                        mention_text = text[start:start+length]
                        if self.my_username and f"@{self.my_username}" == mention_text:
                            is_mention = True
                            break
                
                if is_direct or is_mention:
                    formatted_chat_type = 'direct' if is_direct else 'group'
                    append_to_csv([
                        msg_time, 'Telegram', formatted_chat_type, chat_name,
                        sender, text, is_mention
                    ])
                    print(f"[Telegram] New message from {sender} in {chat_name}")
                    
        except Exception as e:
            print(f"[Telegram] Error during check: {e}")
    
    def run(self):
        """Run the monitor loop"""
        if not self.enabled:
            print("[Telegram] Disabled - missing configuration")
            return
            
        print(f"[Telegram] Starting monitor (interval: {self.check_interval}s)")
        while True:
            self.check_messages()
            time.sleep(self.check_interval)


class TeamsMonitor:
    """Monitor Microsoft Teams for new messages"""
    
    def __init__(self):
        self.tenant_id = os.getenv('TEAMS_TENANT_ID', '')
        self.client_id = os.getenv('TEAMS_CLIENT_ID', '')
        self.client_secret = os.getenv('TEAMS_CLIENT_SECRET', '')
        self.my_username = os.getenv('TEAMS_MY_USERNAME', '')
        self.my_names = parse_names_array(os.getenv('TEAMS_MY_NAMES', '[]'))
        self.check_interval = int(os.getenv('TEAMS_CHECK_INTERVAL_SECONDS', '30'))
        self.last_check_time = datetime.utcnow().isoformat() + 'Z'
        self.access_token: Optional[str] = None
        self.token_expires: float = 0
        self.enabled = bool(self.tenant_id and self.client_id and self.client_secret)
        self.graph_url = "https://graph.microsoft.com/v1.0"
    
    def get_access_token(self) -> Optional[str]:
        """Get access token using MSAL"""
        if self.access_token and time.time() < self.token_expires - 60:
            return self.access_token
            
        try:
            authority = f"https://login.microsoftonline.com/{self.tenant_id}"
            app = msal.ConfidentialClientApplication(
                self.client_id,
                authority=authority,
                client_credential=self.client_secret
            )
            
            result = app.acquire_token_for_client(
                scopes=["https://graph.microsoft.com/.default"]
            )
            
            if "access_token" in result:
                self.access_token = result["access_token"]
                self.token_expires = time.time() + result.get("expires_in", 3600)
                return self.access_token
            else:
                print(f"[Teams] Token error: {result.get('error_description', 'Unknown error')}")
                return None
                
        except Exception as e:
            print(f"[Teams] Error getting access token: {e}")
            return None
    
    def get_headers(self) -> dict:
        token = self.get_access_token()
        return {
            'Authorization': f'Bearer {token}',
            'Content-Type': 'application/json'
        }
    
    def get_chats(self) -> list:
        """Get all chats"""
        try:
            response = requests.get(
                f"{self.graph_url}/me/chats",
                headers=self.get_headers(),
                timeout=30
            )
            if response.status_code == 200:
                return response.json().get('value', [])
        except Exception as e:
            print(f"[Teams] Error getting chats: {e}")
        return []
    
    def get_chat_messages(self, chat_id: str) -> list:
        """Get messages from a chat since last check"""
        try:
            response = requests.get(
                f"{self.graph_url}/me/chats/{chat_id}/messages",
                headers=self.get_headers(),
                params={
                    '$filter': f"createdDateTime gt {self.last_check_time}",
                    '$orderby': 'createdDateTime desc'
                },
                timeout=30
            )
            if response.status_code == 200:
                return response.json().get('value', [])
        except Exception as e:
            print(f"[Teams] Error getting chat messages: {e}")
        return []
    
    def get_teams(self) -> list:
        """Get all teams"""
        try:
            response = requests.get(
                f"{self.graph_url}/me/joinedTeams",
                headers=self.get_headers(),
                timeout=30
            )
            if response.status_code == 200:
                return response.json().get('value', [])
        except Exception as e:
            print(f"[Teams] Error getting teams: {e}")
        return []
    
    def get_channels(self, team_id: str) -> list:
        """Get channels for a team"""
        try:
            response = requests.get(
                f"{self.graph_url}/teams/{team_id}/channels",
                headers=self.get_headers(),
                timeout=30
            )
            if response.status_code == 200:
                return response.json().get('value', [])
        except Exception as e:
            print(f"[Teams] Error getting channels: {e}")
        return []
    
    def get_channel_messages(self, team_id: str, channel_id: str) -> list:
        """Get messages from a channel since last check"""
        try:
            response = requests.get(
                f"{self.graph_url}/teams/{team_id}/channels/{channel_id}/messages",
                headers=self.get_headers(),
                params={
                    '$filter': f"createdDateTime gt {self.last_check_time}",
                    '$orderby': 'createdDateTime desc'
                },
                timeout=30
            )
            if response.status_code == 200:
                return response.json().get('value', [])
        except Exception as e:
            print(f"[Teams] Error getting channel messages: {e}")
        return []
    
    def extract_text_from_body(self, body: dict) -> str:
        """Extract plain text from message body"""
        content = body.get('content', '')
        content_type = body.get('contentType', 'text')
        
        if content_type == 'html':
            # Basic HTML stripping
            import re
            text = re.sub(r'<[^>]+>', '', content)
            return text.strip()
        return content
    
    def check_messages(self):
        """Check for new messages"""
        if not self.enabled:
            return
            
        try:
            new_check_time = datetime.utcnow().isoformat() + 'Z'
            
            # Check direct chats
            chats = self.get_chats()
            for chat in chats:
                chat_id = chat.get('id', '')
                chat_type = chat.get('chatType', '')  # oneOnOne, group, meeting
                chat_topic = chat.get('topic', 'Direct Chat')
                
                messages = self.get_chat_messages(chat_id)
                
                for msg in messages:
                    sender_data = msg.get('from', {}).get('user', {})
                    sender = sender_data.get('displayName', 'Unknown')
                    
                    body = msg.get('body', {})
                    text = self.extract_text_from_body(body)
                    msg_time = msg.get('createdDateTime', '')
                    
                    # Skip own messages
                    if sender == self.my_username or sender_data.get('email', '').startswith(self.my_username):
                        continue
                    
                    is_direct = chat_type == 'oneOnOne'
                    is_mention = contains_mention(text, self.my_username, self.my_names)
                    
                    # Check mentions array
                    mentions = msg.get('mentions', [])
                    for mention in mentions:
                        mentioned_user = mention.get('mentioned', {}).get('user', {})
                        if self.my_username in mentioned_user.get('displayName', ''):
                            is_mention = True
                            break
                    
                    if is_direct or is_mention:
                        formatted_chat_type = 'direct' if is_direct else 'group'
                        append_to_csv([
                            msg_time, 'Teams', formatted_chat_type, chat_topic,
                            sender, text, is_mention
                        ])
                        print(f"[Teams] New message from {sender} in {chat_topic}")
            
            # Check team channels
            teams = self.get_teams()
            for team in teams:
                team_id = team.get('id', '')
                team_name = team.get('displayName', 'Unknown Team')
                
                channels = self.get_channels(team_id)
                for channel in channels:
                    channel_id = channel.get('id', '')
                    channel_name = channel.get('displayName', 'Unknown Channel')
                    
                    messages = self.get_channel_messages(team_id, channel_id)
                    
                    for msg in messages:
                        sender_data = msg.get('from', {}).get('user', {})
                        sender = sender_data.get('displayName', 'Unknown')
                        
                        body = msg.get('body', {})
                        text = self.extract_text_from_body(body)
                        msg_time = msg.get('createdDateTime', '')
                        
                        # Skip own messages
                        if sender == self.my_username:
                            continue
                        
                        is_mention = contains_mention(text, self.my_username, self.my_names)
                        
                        # Check mentions array
                        mentions = msg.get('mentions', [])
                        for mention in mentions:
                            mentioned_user = mention.get('mentioned', {}).get('user', {})
                            if self.my_username in mentioned_user.get('displayName', ''):
                                is_mention = True
                                break
                        
                        if is_mention:
                            full_name = f"{team_name} > {channel_name}"
                            append_to_csv([
                                msg_time, 'Teams', 'channel', full_name,
                                sender, text, is_mention
                            ])
                            print(f"[Teams] New message from {sender} in {full_name}")
            
            self.last_check_time = new_check_time
            
        except Exception as e:
            print(f"[Teams] Error during check: {e}")
    
    def run(self):
        """Run the monitor loop"""
        if not self.enabled:
            print("[Teams] Disabled - missing configuration")
            return
            
        print(f"[Teams] Starting monitor (interval: {self.check_interval}s)")
        while True:
            self.check_messages()
            time.sleep(self.check_interval)


def main():
    """Main entry point"""
    print("=" * 50)
    print("Multi-Platform Chat Assistant")
    print("=" * 50)
    
    # Initialize CSV file
    init_csv()
    print(f"Report file: {CSV_FILE}")
    
    # Create monitors
    rocketchat = RocketChatMonitor()
    telegram = TelegramMonitor()
    teams = TeamsMonitor()
    
    # Start each monitor in a separate thread
    threads = []
    
    if rocketchat.enabled:
        t = threading.Thread(target=rocketchat.run, daemon=True, name="RocketChat")
        threads.append(t)
    else:
        print("[RocketChat] Skipped - not configured")
    
    if telegram.enabled:
        t = threading.Thread(target=telegram.run, daemon=True, name="Telegram")
        threads.append(t)
    else:
        print("[Telegram] Skipped - not configured")
    
    if teams.enabled:
        t = threading.Thread(target=teams.run, daemon=True, name="Teams")
        threads.append(t)
    else:
        print("[Teams] Skipped - not configured")
    
    if not threads:
        print("\nNo platforms configured. Please update .env file.")
        return
    
    # Start all threads
    for t in threads:
        t.start()
        print(f"Started {t.name} monitor thread")
    
    print("\n" + "=" * 50)
    print("Monitoring active. Press Ctrl+C to stop.")
    print("=" * 50 + "\n")
    
    # Keep main thread alive
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nShutting down...")


if __name__ == "__main__":
    main()

