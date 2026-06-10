from microbit import *
import time

uart.init(baudrate=115200)

display.show(Image.TARGET)
sleep(1000)
display.clear()

def leer_sensores():
    try:
        lluvia = pin0.read_analog()
        humedad = pin1.read_analog()
        vaso = pin2.read_analog()
        return lluvia, humedad, vaso
    except Exception:
        return -1, -1, -1

while True:
    try:
        val_lluvia, val_humedad, val_vaso = leer_sensores()

        if val_lluvia != -1:
            payload = "lluvia:{},humedad:{},vaso:{}".format(
                float(val_lluvia), 
                float(val_humedad), 
                float(val_vaso)
            )

            print(payload)

            display.set_pixel(2, 2, 9)
            sleep(50)
            display.set_pixel(2, 2, 0)

        sleep(950)

    except Exception as e:
        display.show(Image.SKULL)
        sleep(2000)
        display.clear()