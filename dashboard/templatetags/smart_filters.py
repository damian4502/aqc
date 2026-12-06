from django import template
from measurements.models import Measurement
from django.core.cache import cache
from dashboard.models import Dashboard
from dashboard.request_timing import tick

register = template.Library()

@register.filter
def smart_float(value, parameter_name=""):
    """Pametno prikaže številko glede na parameter"""
    with tick('smart_float_tag'):
        try:
            float_value = float(value)
            
            # Parametri, ki naj imajo vedno 1 decimalko
            decimal_params = ['temp', 'vlag', 'pm2.5', 'pm10', 'pm1']
            
            if any(p in parameter_name.lower() for p in decimal_params):
                return f"{float_value:.1f}"
            else:
                # Ostali parametri (AQI, CO2, tlak...) → cela števila
                return int(float_value)
                if float_value.is_integer():
                    return int(float_value)
                else:
                    return f"{float_value:.1f}"
        except (ValueError, TypeError):
            return value

@register.simple_tag
def my_dashboards():
    with tick('my_dashboards_tag'):
        return Dashboard.objects.all()

@register.simple_tag
def latest_measurement  (room, param):
    with tick('latest_measurements_tag'):
        key = "last_value" + str(room) + "_" + str(param)
        
        
        try:
            value = cache.get(key, 0)
        except:
            value = 0
        
        #cache.set(key, value, 3600)

        return value
    
@register.simple_tag
def all_parameters  ():
    with tick('all_parameters_tag'):
        key = "all_parameters_v2"
        
        from parameters.models import Parameter
        
        try:
            value = cache.get_or_set(key, Parameter.objects.all(), 3600)
        except:
            value = 0
        
        #cache.set(key, value, 3600)

        return value

@register.simple_tag
def all_rooms  ():
    with tick('all_rooms_tag'):
        key = "all_rooms"
        
        from rooms.models import Room
        
        try:
            value = cache.get_or_set(key, Room.objects.all(), 3600)
        except:
            value = 0
        
        #cache.set(key, value, 3600)

        return value

@register.simple_tag
def all_mqtt_topics  ():
    with tick('all_mqtt_topics'):
        key = "all_mqtt_topics"
        
        from sensors.models import MqttSubscription
        
        try:
            value = cache.get_or_set(key, MqttSubscription.objects.all(), 3600)
        except:
            value = 0
        
        #cache.set(key, value, 3600)

        return value