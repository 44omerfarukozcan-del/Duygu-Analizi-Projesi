from django.contrib import admin
from django.urls import path, include
from django.contrib.auth import views as auth_views
from django.views.decorators.cache import never_cache

urlpatterns = [
    path('admin/', admin.site.urls),
    # Giriş ve Çıkış sayfalarının yönlendirmeleri (geri tuşu 403 CSRF korumalı)
    path(
        'login/',
        never_cache(auth_views.LoginView.as_view(
            template_name='analyzer/login.html',
            redirect_authenticated_user=True,
        )),
        name='login',
    ),
    path('logout/', auth_views.LogoutView.as_view(next_page='/login/'), name='logout'),
    # Kendi uygulamamız
    path('', include('analyzer.urls')),
    # Şifre belirleme yolları
    path('sifre-belirle/', auth_views.PasswordResetView.as_view(), name='password_reset'),
    path('sifre-belirle/gonderildi/', auth_views.PasswordResetDoneView.as_view(), name='password_reset_done'),
    path('sifre-belirle/onayla/<uidb64>/<token>/', auth_views.PasswordResetConfirmView.as_view(), name='password_reset_confirm'),
    path('sifre-belirle/tamamlandi/', auth_views.PasswordResetCompleteView.as_view(), name='password_reset_complete'),
]

