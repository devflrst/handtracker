import os
import urllib.request
import cv2
import pyautogui
import math
import time
import threading
import win32api, win32con  # Низкоуровневое Windows API для обхода лимита FPS
import mediapipe as mp
from mediapipe.tasks import python
from mediapipe.tasks.python import vision

# Проверка ИИ-модели
MODEL_PATH = "hand_landmarker.task"
MODEL_URL = "https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task"

if not os.path.exists(MODEL_PATH):
    print("Скачивание ИИ-модели... Пожалуйста, подождите.")
    opener = urllib.request.build_opener()
    opener.addheaders = [('User-Agent', 'Mozilla/5.0')]
    urllib.request.install_opener(opener)
    urllib.request.urlretrieve(MODEL_URL, MODEL_PATH)

latest_result = None

def print_result(result: vision.HandLandmarkerResult, output_image: mp.Image, timestamp_ms: int):
    global latest_result
    latest_result = result

options = vision.HandLandmarkerOptions(
    base_options=python.BaseOptions(model_asset_path=MODEL_PATH),
    running_mode=vision.RunningMode.LIVE_STREAM,
    result_callback=print_result,
    num_hands=1,
    min_hand_detection_confidence=0.4,
    min_hand_presence_confidence=0.4
)

screen_width, screen_height = pyautogui.size()
cap = cv2.VideoCapture(0)
pyautogui.FAILSAFE = False

# --- НАСТРОЙКИ СВЕРХПЛАВНОСТИ (Без лимитов Windows) ---
start_x, start_y = win32api.GetCursorPos()
target_x, target_y = float(start_x), float(start_y)
curr_x, curr_y = target_x, target_y
running = True

PAD_X = 0.22
PAD_Y = 0.30

# --- РЕЖИМ ИГРЫ ---
# False = обычный режим (абсолютный курсор, для рабочего стола)
# True  = игровой режим (камера двигается от СКОРОСТИ/СМЕЩЕНИЯ руки, как обычная мышь)
GAME_MODE = False

# Сглаженная позиция руки (низкочастотный фильтр, убирает дрожание камеры)
smooth_hand_x, smooth_hand_y = None, None
SMOOTHING = 0.5  # 0..1, меньше = плавнее но инертнее, больше = резче но отзывчивее
gesture_now = False  # текущее состояние жеста "безымянный+мизинец согнуты", для отображения на экране

# Дельта (смещение) руки с прошлого кадра, которую нужно превратить в движение камеры
pending_dx, pending_dy = 0.0, 0.0
pending_lock = threading.Lock()

GAME_SENSITIVITY = 900.0   # чувствительность камеры. Крути под себя
MOVE_DEAD_ZONE = 0.0015    # игнорировать совсем мелкое дрожание руки (в нормализованных координатах)

# --- "Клатч": камера двигается ТОЛЬКО когда безымянный и мизинец согнуты
# (большой, указательный и средний остаются свободны — клики продолжают работать).
# Разогнул безымянный/мизинец -> можно спокойно вернуть руку в удобное положение,
# камера не двигается. Снова согнул -> продолжаешь крутить с новой точки.
# Так можно крутиться на 360°+ сколько угодно раз.

def is_camera_gesture(hand_landmarks):
    """True если безымянный и мизинец согнуты (прижаты к ладони).
    Сравнивает расстояние от запястья до кончика пальца и до его основания (MCP):
    если кончик ближе к запястью, чем основание - палец согнут.
    Устойчиво к повороту руки в кадре."""
    wrist = hand_landmarks[0]

    def is_curled(tip_id, mcp_id):
        tip = hand_landmarks[tip_id]
        mcp = hand_landmarks[mcp_id]
        d_tip = math.hypot(tip.x - wrist.x, tip.y - wrist.y)
        d_mcp = math.hypot(mcp.x - wrist.x, mcp.y - wrist.y)
        return d_tip < d_mcp * 1.05

    ring_curled = is_curled(16, 13)
    pinky_curled = is_curled(20, 17)
    return ring_curled and pinky_curled

# Высокочастотный поток интерполяции (работает на частоте обновления экрана)
def mouse_smoother_thread():
    global curr_x, curr_y, target_x, target_y, running, pending_dx, pending_dy

    while running:
        if GAME_MODE:
            # Забираем накопленное смещение и "выливаем" его небольшими порциями
            # на высокой частоте — так движение камеры выглядит плавным,
            # даже если камера даёт всего 30 кадров в секунду.
            with pending_lock:
                dx, dy = pending_dx, pending_dy
                pending_dx, pending_dy = 0.0, 0.0

            if dx != 0.0 or dy != 0.0:
                try:
                    win32api.mouse_event(win32con.MOUSEEVENTF_MOVE, int(dx), int(dy), 0, 0)
                except:
                    pass
            time.sleep(0.005)
        else:
            distance = math.hypot(target_x - curr_x, target_y - curr_y)

            if distance > 2:
                step = 0.18
                curr_x += (target_x - curr_x) * step
                curr_y += (target_y - curr_y) * step
                try:
                    win32api.SetCursorPos((int(curr_x), int(curr_y)))
                except:
                    pass

            time.sleep(0.002)

smooth_thread = threading.Thread(target=mouse_smoother_thread)
smooth_thread.daemon = True
smooth_thread.start()

# --- Состояния кликов ---
left_click_down = False
right_click_down = False

with vision.HandLandmarker.create_from_options(options) as landmarker:
    print("\n[УСПЕШНО] Низкоуровневый обход FPS активирован.")
    print("Нажми 'G' чтобы переключить обычный режим / игровой режим (для Minecraft).")
    print("Для выхода нажмите 'Q' в окне видео.")

    while True:
        _, frame = cap.read()
        if not _:
            continue

        frame = cv2.flip(frame, 1)
        h, w, _ = frame.shape
        rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)

        mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb_frame)
        timestamp = int(time.time() * 1000)
        landmarker.detect_async(mp_image, timestamp)

        if latest_result and latest_result.hand_landmarks and len(latest_result.hand_landmarks) > 0:
            my_hand = latest_result.hand_landmarks[0]

            pt_thumb = my_hand[4]
            pt_index_tip = my_hand[8]
            pt_middle_tip = my_hand[12]
            pt_index_base = my_hand[5]

            ix, iy = int(pt_index_tip.x * w), int(pt_index_tip.y * h)
            tx, ty = int(pt_thumb.x * w), int(pt_thumb.y * h)
            mx, my = int(pt_middle_tip.x * w), int(pt_middle_tip.y * h)

            left_dist = math.hypot(ix - tx, iy - ty)
            right_dist = math.hypot(mx - tx, my - ty)

            CLICK_THRESHOLD = 32
            RELEASE_THRESHOLD = 46
            FREEZE_THRESHOLD = 52

            norm_x = (pt_index_base.x - PAD_X) / (1.0 - 2 * PAD_X)
            norm_y = (pt_index_base.y - PAD_Y) / (1.0 - 2 * PAD_Y)
            norm_x = max(0.0, min(1.0, norm_x))
            norm_y = max(0.0, min(1.0, norm_y))

            is_frozen = left_dist < FREEZE_THRESHOLD or right_dist < FREEZE_THRESHOLD
            gesture_now = is_camera_gesture(my_hand) if GAME_MODE else False

            if is_frozen:
                target_x, target_y = curr_x, curr_y
                # В заморозке не копим дельту и сбрасываем сглаженную позицию,
                # чтобы после разжатия пальцев камера не "прыгнула" одним рывком.
                smooth_hand_x, smooth_hand_y = None, None
            else:
                target_x = norm_x * screen_width
                target_y = norm_y * screen_height

                if GAME_MODE:
                    if not gesture_now:
                        # Жест отпущен -> "клатч" отпущен: можно спокойно вернуть
                        # руку в удобное положение, камера не реагирует.
                        smooth_hand_x, smooth_hand_y = None, None
                    elif smooth_hand_x is None:
                        # Момент захвата жеста -> запоминаем стартовую точку,
                        # без прыжка (движение начнётся только со следующего кадра).
                        # Проверяем именно smooth_hand_x, а не отдельный флаг состояния,
                        # чтобы не было рассинхрона с логикой заморозки выше.
                        smooth_hand_x, smooth_hand_y = norm_x, norm_y
                    else:
                        prev_x, prev_y = smooth_hand_x, smooth_hand_y
                        smooth_hand_x += (norm_x - smooth_hand_x) * SMOOTHING
                        smooth_hand_y += (norm_y - smooth_hand_y) * SMOOTHING

                        raw_dx = smooth_hand_x - prev_x
                        raw_dy = smooth_hand_y - prev_y

                        if abs(raw_dx) < MOVE_DEAD_ZONE:
                            raw_dx = 0.0
                        if abs(raw_dy) < MOVE_DEAD_ZONE:
                            raw_dy = 0.0

                        with pending_lock:
                            pending_dx += raw_dx * GAME_SENSITIVITY
                            pending_dy += raw_dy * GAME_SENSITIVITY

            # --- Левый клик (индекс + большой) ---
            if left_dist < CLICK_THRESHOLD and not left_click_down:
                left_click_down = True
                win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
                time.sleep(0.05)
                win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
            elif left_dist > RELEASE_THRESHOLD:
                left_click_down = False

            # --- Правый клик (средний + большой) ---
            if right_dist < CLICK_THRESHOLD and not right_click_down:
                right_click_down = True
                win32api.mouse_event(win32con.MOUSEEVENTF_RIGHTDOWN, 0, 0, 0, 0)
                time.sleep(0.05)
                win32api.mouse_event(win32con.MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0)
            elif right_dist > RELEASE_THRESHOLD:
                right_click_down = False

        mode_label = "GAME (по движению руки)" if GAME_MODE else "DESKTOP (по позиции)"
        cv2.putText(frame, f"Mode: {mode_label}  [G to toggle]", (10, 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 0), 2)

        if GAME_MODE:
            clutch_label = "camera ON (ring+pinky folded)" if gesture_now else "camera paused - fold ring+pinky"
            clutch_color = (0, 255, 0) if gesture_now else (0, 165, 255)
            cv2.putText(frame, clutch_label, (10, 60),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, clutch_color, 2)
        cv2.imshow('Hand Mouse (Press Q to Exit)', frame)

        key = cv2.waitKey(1) & 0xFF
        if key == ord('q'):
            running = False
            break
        elif key == ord('g'):
            GAME_MODE = not GAME_MODE
            smooth_hand_x, smooth_hand_y = None, None
            gesture_now = False
            with pending_lock:
                pending_dx, pending_dy = 0.0, 0.0
            curr_x, curr_y = win32api.GetCursorPos()
            target_x, target_y = curr_x, curr_y

cap.release()
cv2.destroyAllWindows()
