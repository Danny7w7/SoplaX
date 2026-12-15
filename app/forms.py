from uuid import uuid4

from django import forms
from django.contrib.auth import authenticate
from django.contrib.auth.forms import SetPasswordForm, UserCreationForm
from django.core.validators import MaxLengthValidator
from django.utils.translation import gettext_lazy as _

from .models import Usuario, normalize_account_email


class AccountEmailForm(forms.Form):
    email = forms.EmailField(label=_("Email address"), max_length=254)

    def clean_email(self):
        return normalize_account_email(self.cleaned_data["email"])


class EmailLoginForm(AccountEmailForm):
    password = forms.CharField(label=_("Password"), strip=False, max_length=4096, widget=forms.PasswordInput)

    def __init__(self, request=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.request = request
        self.user = None
        self.fields["password"].widget.attrs["autocomplete"] = "current-password"

    def clean(self):
        cleaned_data = super().clean()
        email = cleaned_data.get("email")
        password = cleaned_data.get("password")
        if email is None or password is None:
            return cleaned_data

        account = Usuario.objects.filter(email=email).only("email", "username").first()
        if account is not None and account.email == email:
            self.user = authenticate(self.request, username=account.username, password=password)
        else:
            # Match the work done for an incorrect password on a known account.
            Usuario().set_password(password)
        if self.user is None:
            raise forms.ValidationError(_("Incorrect email address or password."), code="invalid_login")
        return cleaned_data

    def get_user(self):
        return self.user


class RegistrationForm(UserCreationForm):
    first_name = forms.CharField(
        label=_("Display name (optional)"),
        max_length=50,
        required=False,
        help_text=_("Shown only in your account menu. Leave blank for privacy."),
    )

    class Meta:
        model = Usuario
        fields = ("first_name",)

    def __init__(self, *args, email, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.email = email
        self.instance.username = uuid4().hex
        self.fields["first_name"].widget.attrs.update({
            "autocomplete": "nickname",
            "placeholder": _("Optional alias"),
        })
        for name in ("password1", "password2"):
            self.fields[name].validators.append(MaxLengthValidator(4096))

    def clean_first_name(self):
        return (self.cleaned_data.get("first_name") or "").strip()


class MemberProfileForm(forms.ModelForm):
    first_name = forms.CharField(
        label=_("Display name (optional)"),
        max_length=50,
        required=False,
        help_text=_("Shown only in your account menu. Leave blank to use your email alias."),
    )

    class Meta:
        model = Usuario
        fields = ("first_name",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["first_name"].widget.attrs.update({
            "autocomplete": "nickname",
            "placeholder": _("Optional alias"),
        })

    def clean_first_name(self):
        return (self.cleaned_data.get("first_name") or "").strip()


class AccountSetPasswordForm(SetPasswordForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ("new_password1", "new_password2"):
            self.fields[name].validators.append(MaxLengthValidator(4096))
