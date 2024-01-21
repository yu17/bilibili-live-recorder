import asyncio
import http.cookies
import aiohttp
import os,time
#import signal,sys
import xml.sax.saxutils as xmlutil
#from concurrent.futures import CancelledError
#import multiprocessing
from threading import Thread

import blivedm.blivedm as blivedm
import blivedm.blivedm.models.web as web_models
#import utils

class msg_handler(blivedm.BaseHandler):
    def __init__(self, saving_file, init_time):
        self.saving_file=saving_file
        self.init_time=init_time

    #def _on_heartbeat(self, client: blivedm.BLiveClient, message: web_models.HeartbeatMessage):
    #    print(f'[{client.room_id}] Heartbeat')

    def _on_danmaku(self, client: blivedm.BLiveClient, message: web_models.DanmakuMessage):
        curtime = message.timestamp/1000
        self.saving_file.write(f'[{message.timestamp}][DANMAKU]({curtime-self.init_time:.3f},{message.mode},{message.font_size},{message.color},{message.msg_type})<{message.uid},"{xmlutil.escape(message.uname)}",{message.user_level},{message.ulevel_color},{xmlutil.escape(str(message.ulevel_rank))},{message.privilege_type},{message.admin},{message.vip},{message.svip},{message.urank},{message.uname_color}><{xmlutil.escape(message.medal_name)},{message.medal_level},{client.room_id},"{xmlutil.escape(message.runame)}",{message.mcolor},{message.special_medal}>{xmlutil.escape(message.msg)}\n')
        self.saving_file.flush()


    def _on_gift(self, client: blivedm.BLiveClient, message: web_models.GiftMessage):
        self.saving_file.write(f'[{message.timestamp*1000}][GIFT]({message.timestamp-self.init_time:.3f},{message.gift_name},{message.gift_id},{message.gift_type},{message.num},{message.action},{message.price})<{message.uid},"{message.uname}",{message.guard_level}>{message.coin_type},{message.total_coin}\n')
        self.saving_file.flush()

    def _on_buy_guard(self, client: blivedm.BLiveClient, message: web_models.GuardBuyMessage):
        curtime = time.time()
        self.saving_file.write(f'[{int(curtime*1000)}][GUARD]({curtime-self.init_time:.3f},{message.gift_name},{message.gift_id},{message.num},{message.price})<{message.uid},"{xmlutil.escape(message.username)}",{message.guard_level}>{message.start_time},{message.end_time}\n')
        self.saving_file.flush()

    def _on_super_chat(self, client: blivedm.BLiveClient, message: web_models.SuperChatMessage):
        #danmaku type: 1 - normal, 4 - bottom, 5 - top, 6 - reverse, 7 - special(unknown), 8 - hidden
        curtime = message.start_time
        color = int(message.background_color[1:],16)
        pricecolor = int(message.background_price_color[1:],16)
        self.saving_file.write(f'[{curtime*1000}][SUPERCHAT]({curtime-self.init_time:.3f},{message.gift_name},{message.gift_id},{color},{pricecolor},{message.start_time},{message.end_time},{message.time},{message.price})<{message.uid},"{xmlutil.escape(message.uname)}",{message.user_level},{message.guard_level}>{xmlutil.escape(message.message)}\n')
        self.saving_file.flush()

class BLiveLARlogger():
    def __init__(self, room_id, saving_path='sample.lar', sessdata=''):
        self.room_id=room_id
        self.saving_path = saving_path
        self.sessdata=sessdata

        self.saving_file = None
        self.run_flag=0

    def run_init(self):
        self.session=aiohttp.ClientSession()
        self.cookies=http.cookies.SimpleCookie()
        self.cookies['SESSDATA']=self.sessdata
        self.cookies['SESSDATA']['domain']='bilibili.com'
        self.session.cookie_jar.update_cookies(self.cookies)

        self.saving_file = open(self.saving_path,'a')
        self.init_time = time.time()
        self.run_flag=1

    async def loop_main(self):
        self.run_init()
        try:
            await self.loop_wait()
        finally:
            await self.session.close()
            self.saving_file.close()

    async def loop_wait(self):
        self.client=blivedm.BLiveClient(self.room_id, session=self.session)
        self.handler=msg_handler(self.saving_file,self.init_time)
        self.client.set_handler(self.handler)
        self.client.start()
        try:
            while (self.run_flag):
                await asyncio.sleep(30)
            self.client.stop()
            await self.client.join()
        finally:
            self.client.stop_and_close()

    def loop_proc(self):
        asyncio.run(self.loop_main())

    def terminate(self):
        self.run_flag=0

#        if self.is_running:
#            utils.print_log("Cut 1.")
#            future = self.stop()
#            utils.print_log("Cut 2.")
#            future.add_done_callback(lambda _future: asyncio.ensure_future(self.close()))
#            utils.print_log("Cut 3.")
#        else:
#            utils.print_log("Cut 4.")
#            asyncio.ensure_future(self.close())
#            utils.print_log("Cut 5.")
#        #self.async_loop.stop()
#        utils.print_log("Cut 6.")
#        self.async_proc.terminate()
#        utils.print_log("Cut 7.")
#        self.async_proc.join()
#        utils.print_log("Cut 8.")
#        self.saving_file.close()
#        utils.print_log(self.room_id, 'Live Activity Record saved at '+self.saving_path)
