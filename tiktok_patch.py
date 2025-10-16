# tiktok_patch.py
# Monkey-patch планировщика в tiktok_uploader: более живучие селекторы и ожидания.
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

def _click_candidates(driver, candidates, timeout=15):
    last_err = None
    for by, sel in candidates:
        try:
            el = WebDriverWait(driver, timeout).until(EC.element_to_be_clickable((by, sel)))
            el.click()
            return True
        except Exception as e:
            last_err = e
    raise last_err or RuntimeError("No clickable element from candidates")

def _set_value_js(driver, el, value):
    driver.execute_script("arguments[0].removeAttribute('readonly');", el)
    driver.execute_script("arguments[0].value = arguments[1];", el, value)
    driver.execute_script("arguments[0].dispatchEvent(new Event('input', {bubbles:true}));", el)

def _find_any(driver, candidates, timeout=15):
    last_err = None
    for by, sel in candidates:
        try:
            return WebDriverWait(driver, timeout).until(EC.presence_of_element_located((by, sel)))
        except Exception as e:
            last_err = e
    raise last_err or RuntimeError("Element not found in candidates")

def apply_patch():
    # Импортируем внутренности либы
    import tiktok_uploader  # noqa
    # Найди модуль/функцию, где ставится расписание.
    # У большинства форков это что-то вроде tiktok_uploader.core.schedule.open_and_set_schedule
    try:
        from tiktok_uploader.core import schedule as core_schedule
    except Exception:
        # резерв — если структура иная
        return

    def set_schedule_patched(driver, when_dt):
        """
        driver  — Selenium webdriver
        when_dt — naive UTC datetime, уже конвертированный снаружи
        """
        # 1) Открыть панель расписания/включить свитч
        switch_candidates = [
            (By.XPATH, "//label[contains(., 'Schedule')]/preceding::input[1]"),
            (By.XPATH, "//*[contains(@data-e2e,'schedule') and (self::button or self::div or self::span)]"),
            (By.XPATH, "//button[contains(., 'Schedule')]"),
            (By.XPATH, "//span[contains(., 'Schedule')]/ancestor::button"),
            # любой toggle-элемент рядом с текстом
            (By.XPATH, "//*[contains(., 'Schedule')]/ancestor::*[self::button or self::label]"),
        ]
        try:
            _click_candidates(driver, switch_candidates, timeout=12)
        except Exception:
            # возможно уже открыт — ок
            pass

        # 2) Найти поля даты/времени
        # форматируем дату/время в локали сайта; часто берёт браузерную, но дата/время поля — стандартизированы
        # Попробуем сперва стандартные input[type=date/time]
        date_input = None
        time_input = None
        try:
            date_input = _find_any(driver, [
                (By.XPATH, "//input[@type='date']"),
                (By.XPATH, "//input[contains(@aria-label,'date') or contains(@placeholder,'date') or contains(@name,'date')]"),
            ], timeout=10)
        except Exception:
            pass
        try:
            time_input = _find_any(driver, [
                (By.XPATH, "//input[@type='time']"),
                (By.XPATH, "//input[contains(@aria-label,'time') or contains(@placeholder,'time') or contains(@name,'time')]"),
            ], timeout=10)
        except Exception:
            pass

        # 3) Если не нашли — иногда это один input datetime-local
        if not date_input and not time_input:
            dt_local_input = _find_any(driver, [
                (By.XPATH, "//input[@type='datetime-local']"),
                (By.XPATH, "//*[self::input and (contains(@aria-label,'date') or contains(@aria-label,'time'))]"),
            ], timeout=15)
            # Приводим к строке вида "YYYY-MM-DDThh:mm"
            dt_str = when_dt.strftime("%Y-%m-%dT%H:%M")
            _set_value_js(driver, dt_local_input, dt_str)
        else:
            # Отдельные поля
            date_str = when_dt.strftime("%Y-%m-%d")
            time_str = when_dt.strftime("%H:%M")
            if date_input:
                _set_value_js(driver, date_input, date_str)
            if time_input:
                _set_value_js(driver, time_input, time_str)

        # 4) Подтвердить (Save/Done/OK)
        confirm_candidates = [
            (By.XPATH, "//button[contains(., 'Save')]"),
            (By.XPATH, "//button[contains(., 'Schedule')]"),
            (By.XPATH, "//button[contains(., 'Done')]"),
            (By.XPATH, "//div[contains(@role,'dialog')]//button[.//span[contains(.,'Save') or contains(.,'Schedule') or contains(.,'Done')]]"),
        ]
        try:
            _click_candidates(driver, confirm_candidates, timeout=10)
        except Exception:
            # Некоторые версии применяют сразу при вводе — ок
            pass

        return True

    # Меняем функцию в модуле
    core_schedule.set_schedule = set_schedule_patched
